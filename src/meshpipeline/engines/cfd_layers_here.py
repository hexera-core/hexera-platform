# Responsibility: Boundary layers typed with faces picked on the model ("5 wall layers here", "no layers here", "layers only on these faces") on the flow route - read for those faces, built on them as a patch of their own while meshing, measured on the built mesh (docs/RULES.md CFDREQ-64, CFDREQ-65).
# Owns: the reading's layers_local entries and rows, the wall surface split on the picked faces (<wall>_lay<k> regions and their record), each engine's per-patch layer counts and the fold back into the declared wall, the measured row.
# Boundaries: requirement dicts, staged STL files and the case's dict text; it runs no mesher. The picked faces' own triangles come from engines/cfd_picked (CFDREQ-34), the layer count on the built mesh from engines/layer_census.
# Collaborates with: engines/mesh_requirements (decide calls scope), engines/cfd_picked (resolve, framed, triangles), engines/snappy/snappy_runner and engines/cfmesh/cfmesh_runner (the cases), engines/cfmesh/native (the fold), engines/cfd_requirements (Ask rows, steer, report).
"""BOUNDARY LAYERS ON THE FACES THE USER PICKED.

A note sent with faces picked on the model is for those faces (NOTE-17). Before this, "5 wall layers here" was read
into the whole mesh's layer count and built on every wall. Now (CFDREQ-64):

* the reading (`scope`) moves a layer setting typed with picks into `layers_local` - one entry per ask, with the
  faces - and takes it off the whole mesh's layers; words of layers with picks and no number read ("add wall layers
  on these faces", "no layers here") make an entry too. "only" / "nowhere else" leaves the rest of the wall bare.
* each picked face is resolved to its own triangles like a size (cfd_picked, picked_<n>.stl);
* the staged wall surface is split where it lies on those triangles (`split`): the picked part becomes its own region
  <region>_lay<k>, so the mesher makes a patch of it and sets its layers on its own; after meshing the patch is
  folded back into the wall it was cut from (createPatch), so the delivered boundary is the one the user signed.
  snappyHexMesh: a per-patch nSurfaceLayers (the split surface is a file of its own under triSurface/layers_here, so
  the review surface and the feature edges stay the uncut wall's). cfMesh: a per-patch patchBoundaryLayers entry
  (allowedDiscontinuity 1). Other meshers set one stack for every wall: the nearest there is, told.
* the row is "applied" only when the built mesh measures it (CFDREQ-65, `report_row`): the layers counted on the wall
  faces lying on the picked faces, and on the rest of the wall.
"""
from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: layers typed with faces picked are read for those faces and built on them as their own patch (rule id, cited in code)
RULE_BUILT = "CFDREQ-64"
#: ...and told applied only when the built mesh has them there
RULE_MEASURED = "CFDREQ-65"
#: the requirements' key, and the field of its rows
KEY = FIELD = "layers_local"
#: the split's record beside the case
FILE = "layers_here.json"
#: a picked region's name: <region it was cut from><SUFFIX><k>
SUFFIX = "_lay"
#: the split surfaces live here, under constant/triSurface - never a review surface, never a feature surface
SUBDIR = "layers_here"
#: "layers here" with no number on a wall the plan gives none
DEFAULT_COUNT = 3
#: the meshers that set layers on a patch of their own
ENGINES = frozenset({"snappy", "cfmesh"})
#: the meshers that make no boundary layers at all
NO_LAYER_ENGINES = frozenset({"gmsh", "snapgrid"})
#: a staged wall triangle lies on a picked face when its corners and centre are within this share of the model's
#: diagonal of the picked triangles (or EDGE_SHARE of their typical edge, which covers a coarse picked tessellation)...
TOL_SHARE = 2e-3
EDGE_SHARE = 0.1
#: ...and its normal within this angle of theirs (either way round)
NORMAL_DEG = 30.0
#: the most points a picked surface is sampled with
MAX_SAMPLES = 400_000
#: the points _samples makes per square of its spacing h of surface, at most (halved triangles, 7 points each)
SAMPLE_DENSITY = 28.0
#: "no layers here" is met when at most this share of the picked faces' area has a layer
NONE_SHARE = 0.10
#: the fewest wall faces on a picked place for a measure
MIN_FACES = 3

_LAYER_WORDS = re.compile(r"\b(?:boundary|wall|prism|inflation|near[- ]wall)\s+layers?\b|\b\d{1,2}\s+(?:\w+\s+)?layers?\b|"
                          r"\blayers?\s+(?:here|there|on|at|only|to)\b", re.I)
_NONE_WORDS = re.compile(r"\b(?:no|zero|without|remove|skip|drop)\b(?:\s+\w+){0,2}?\s+layers?\b|\b0\s+(?:\w+\s+)?layers?\b",
                         re.I)
_COUNT = re.compile(r"\b(\d{1,2})\s+(?:\w+\s+){0,2}?layers?\b", re.I)
_LAYER_KEYS = {"count": "count", "first_height": "first_mm", "total_thickness": "total_mm", "growth": "growth",
               "y_plus": "y_plus"}


# -- the reading ---------------------------------------------------------------------------------------------------

def _only(words: str) -> bool:
    from meshpipeline.engines.mesh_requirements import _ONLY_THERE
    return bool(_ONLY_THERE.search(str(words or "")))


def asked_words(e: Mapping) -> str:
    """The row as the user reads it: "5 boundary layers on the face you picked (...)"."""
    from meshpipeline.engines.mesh_requirements import _layer_words
    where = str(e.get("where") or "the faces you picked")
    what = str(e.get("what") or "count")
    if what == "count":
        n = e.get("count")
        if n is None:
            head = "boundary layers"
        else:
            head = _layer_words("count", int(n))
        tail = " and none elsewhere" if e.get("only") and n != 0 else ""
        return f"{head} on {where}{tail}"
    v = float(e.get("value") or 0.0)
    return f"{_layer_words(what, v, v)} on {where}"


def scope(req: dict, notes, not_applied=()) -> list[str]:
    """CFDREQ-64: THE LAYERS TYPED WITH FACES PICKED, FOR THOSE FACES. A `layers:*` row whose words are in a note sent
    with faces picked (not a mark's: VER-mark3 keeps those) and do not say the whole mesh leaves the whole mesh's
    layers for `req["layers_local"]` ({id, what, count | value, only, faces, labels, sigs, where, quote, rule}); its
    row's field becomes "layers_local". A note with picks that speaks of layers and had no layer setting read from it
    gets an entry of its own: no layers when it says none, else the count it names, else the plan's own (None). The
    note's words are taken off `not_applied` (returned). Changes `req` in place. In code, never the model."""
    from meshpipeline.contracts.user_notes import mark_of, said
    from meshpipeline.engines import mesh_requirements as MR

    left = list(not_applied or [])
    if not isinstance(req, dict):
        return left
    carrying = [(dict(n), said(n)) for n in notes or ()
                if isinstance(n, Mapping) and n.get("faces") and not mark_of(n)]
    if not carrying:
        return left
    _lay = req.get("layers")
    lay: dict = _lay if isinstance(_lay, dict) else {}
    out = req.setdefault(KEY, [])
    taken: set[int] = set()

    def note_of(quote) -> tuple[int, dict, str] | None:
        q = MR._squash(str(quote or ""))
        if len(q) < 2:
            return None
        return next(((i, n, w) for i, (n, w) in enumerate(carrying) if q in MR._squash(w)), None)

    def entry(rid: str, what: str, value, n: dict, words: str, quote: str) -> dict:
        faces = list(n.get("faces") or ())
        e = {"id": rid, "what": what, "quote": quote, "only": _only(words) and what == "count" and value != 0,
             "faces": [str(f.get("id")) for f in faces], "labels": [str(f.get("label") or "") for f in faces],
             "sigs": [f.get("sig") for f in faces], "where": MR.picked_where(faces), "rule": RULE_BUILT}
        if what == "count":
            e["count"] = None if value is None else int(value)
        else:
            e["value"] = value
        return e

    for r in req.get("rows") or []:
        fld = str(r.get("field") or "")
        if not fld.startswith("layers:") or MR.says_whole_mesh(r.get("quote")):
            continue
        got = note_of(r.get("quote"))
        if got is None:
            continue
        i, n, words = got
        what = fld.split(":", 1)[1]
        key = _LAYER_KEYS.get(what)
        value = lay.get(key) if key else None
        if key and key in lay:
            lay[key] = None
        e = entry(str(r.get("id")), what, value, n, words, str(r.get("quote") or ""))
        r["field"] = FIELD
        r["asked"] = asked_words(e)
        r["rule"] = RULE_BUILT
        out.append(e)
        taken.add(i)
    for i, (n, words) in enumerate(carrying):
        if i in taken or not _LAYER_WORDS.search(words) or MR.says_whole_mesh(words):
            continue
        m = _COUNT.search(words)
        count = 0 if _NONE_WORDS.search(words) else (int(m.group(1)) if m else None)
        rid = f"lh{i + 1}"
        e = entry(rid, "count", count, n, words, words[:200])
        req.setdefault("rows", []).append({"id": rid, "field": FIELD, "quote": words[:200], "asked": asked_words(e),
                                           "rule": RULE_BUILT})
        out.append(e)
        w = MR._squash(words)
        left = [q for q in left if not (MR._squash(str(q)) and MR._squash(str(q)) in w)]
    if not out:
        req.pop(KEY, None)
    return left


def entries(req: Mapping | None) -> list[dict]:
    return [dict(e) for e in (req or {}).get(KEY) or () if isinstance(e, Mapping) and e.get("faces")]


def count_entries(req: Mapping | None) -> list[dict]:
    return [e for e in entries(req) if e.get("what") == "count"]


# -- the split -----------------------------------------------------------------------------------------------------

def _normals(T: np.ndarray) -> np.ndarray:
    n = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    return np.divide(n, ln, out=np.zeros_like(n), where=ln > 0)


def _samples(P: np.ndarray, h: float) -> tuple[np.ndarray, np.ndarray]:
    """Points over the picked triangles no farther apart than `h`, and the normal of the triangle each lies on.
    Each triangle is halved across its longest edge until no edge is longer than `h` (a CAD face of one or two long
    triangles is sampled as finely as a small one; a sliver grows along its length only), then its corners, edge
    middles and centre are the points."""
    P = np.asarray(P, dtype=float).reshape(-1, 3, 3)
    if not len(P):
        return np.zeros((0, 3)), np.zeros((0, 3))
    h = max(float(h), 1e-12)
    T, N = P, _normals(P)
    done_t, done_n = [], []
    for _ in range(64):
        e = np.stack([np.linalg.norm(T[:, (k + 1) % 3] - T[:, k], axis=1) for k in range(3)], axis=1)
        long = e.max(axis=1) > h
        done_t.append(T[~long])
        done_n.append(N[~long])
        T, N, e = T[long], N[long], e[long]
        if not len(T):
            break
        k = np.argmax(e, axis=1)                      # the longest edge runs from corner k to corner k+1
        r = np.arange(len(T))
        a, b, c = T[r, k], T[r, (k + 1) % 3], T[r, (k + 2) % 3]
        m = 0.5 * (a + b)
        T = np.concatenate([np.stack([a, m, c], axis=1), np.stack([m, b, c], axis=1)])
        N = np.concatenate([N, N])
    done_t.append(T)
    done_n.append(N)
    T, N = np.concatenate(done_t), np.concatenate(done_n)
    pts = np.concatenate([T.reshape(-1, 3), 0.5 * (T + T[:, [1, 2, 0]]).reshape(-1, 3), T.mean(axis=1)])
    nrm = np.concatenate([np.repeat(N, 3, axis=0), np.repeat(N, 3, axis=0), N])
    return pts, nrm


def on_picked(T, P, *, diag: float) -> np.ndarray:
    """Which triangles of `T` (n, 3, 3) lie on the picked triangles `P` (m, 3, 3), both in metres: every corner and
    the centre within the tolerance of the picked surface, the normal within NORMAL_DEG of the picked triangle's at
    its centre (either way round: the two tessellations need not agree on a side)."""
    from scipy.spatial import cKDTree

    T = np.asarray(T, dtype=float).reshape(-1, 3, 3)
    P = np.asarray(P, dtype=float).reshape(-1, 3, 3)
    if not len(T) or not len(P):
        return np.zeros(len(T), dtype=bool)
    edges = np.linalg.norm(P - np.roll(P, 1, axis=1), axis=2).reshape(-1)
    span = float(np.linalg.norm(P.reshape(-1, 3).max(0) - P.reshape(-1, 3).min(0)))
    tol = max(TOL_SHARE * float(diag), EDGE_SHARE * float(np.median(edges)) if len(edges) else 0.0)
    if span > 0:
        tol = min(tol, 0.25 * span)
    area = float(0.5 * np.linalg.norm(np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0]), axis=1).sum())
    h = max(0.5 * tol, math.sqrt(SAMPLE_DENSITY * area / MAX_SAMPLES) if area > 0 else 0.0, 1e-12)
    tol = max(tol, h)
    pts, nrm = _samples(P, h)
    tree = cKDTree(pts)
    cen = T.mean(axis=1)
    q = np.concatenate([T[:, 0], T[:, 1], T[:, 2], cen])
    d, idx = tree.query(q, distance_upper_bound=tol)
    near = np.isfinite(d).reshape(4, len(T)).all(axis=0)
    ic = idx[3 * len(T):]
    ok = near.copy()
    sel = np.flatnonzero(near)
    if len(sel):
        cosang = np.abs((_normals(T[sel]) * nrm[ic[sel]]).sum(axis=1))
        ok[sel] = cosang >= math.cos(math.radians(NORMAL_DEG))
    return ok


@dataclass
class Split:
    """The wall surface split on the picked faces: every region of the split surface in order (the regions it had
    first, then the picked ones), each picked region's own source region, the entries each picked region serves."""
    names: list[str]
    source: dict[str, str]
    by_entry: dict[str, list[str]]
    file: str = ""
    areas: dict[str, float] = field(default_factory=dict)

    @property
    def picked(self) -> list[str]:
        return list(self.source)

    def record(self) -> dict:
        return {"rule": RULE_BUILT, "names": self.names, "source": self.source, "by_entry": self.by_entry,
                "file": self.file, "areas": self.areas}


def split(solids: Mapping[str, Any], picks: list[tuple[str, np.ndarray]], *, walls=None) -> tuple[dict, Split] | None:
    """The named solids with the triangles of each wall solid (`walls`: their names; None: every solid) that lie on a
    picked place cut out into <solid><SUFFIX><k> (k: the place's order in `picks`, a later place winning a triangle two
    share). ({name: triangles}, Split) - the solids as given first, then the picked ones - or None when no wall
    triangle lies on any picked place."""
    arrs = {str(n): np.asarray(t, dtype=float).reshape(-1, 3, 3) for n, t in solids.items()}
    wall_set = set(arrs) if walls is None else {str(w) for w in walls}
    allpts = np.concatenate([a.reshape(-1, 3) for a in arrs.values() if len(a)]) if arrs else np.zeros((0, 3))
    if not len(allpts) or not picks:
        return None
    diag = float(np.linalg.norm(allpts.max(0) - allpts.min(0)))
    label = {n: np.full(len(a), -1, dtype=int) for n, a in arrs.items()}
    for k, (_eid, P) in enumerate(picks):
        if P is None or not len(P):
            continue
        for n, a in arrs.items():
            if n in wall_set and len(a):
                label[n][on_picked(a, P, diag=diag)] = k
    if not any((lab >= 0).any() for lab in label.values()):
        return None
    out: dict[str, np.ndarray] = {}
    source: dict[str, str] = {}
    by_entry: dict[str, list[str]] = {}
    areas: dict[str, float] = {}
    for n, a in arrs.items():
        rest = a[label[n] < 0]
        if len(rest):
            out[n] = rest
    for n, a in arrs.items():
        for k, (eid, _P) in enumerate(picks):
            sel = label[n] == k
            if not sel.any():
                continue
            name = f"{n}{SUFFIX}{k + 1}"
            out[name] = a[sel]
            source[name] = n
            by_entry.setdefault(str(eid), []).append(name)
            t = a[sel]
            areas[name] = float(0.5 * np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum())
    return out, Split(names=list(out), source=source, by_entry=by_entry, areas=areas)


def _picks(ask, ws: Path, box) -> list[tuple[str, np.ndarray]]:
    """The count entries' picked triangles in the staged frame (cfd_picked.framed); a place not found is told on its
    row (not applied, why) and left out."""
    from meshpipeline.engines import cfd_picked as CP

    got = CP.framed(ws, box)
    out = []
    for e in count_entries(ask.req):
        r = got.get(str(e["id"])) or {}
        where = str(e.get("where") or "the faces you picked")
        t = CP.triangles(ws, r["file"]) if r.get("file") else None
        if t is None:
            ask.not_here(e["id"], r.get("gone") or f"{where} could not be found on this model", rule=RULE_BUILT)
            continue
        out.append((str(e["id"]), t))
    return out


def tell_heights(ask) -> None:
    """A layer height, stack or growth typed with faces picked: the nearest there is - the faces keep the wall's own
    (these meshers set one layer height for every wall), told."""
    for e in entries(getattr(ask, "req", None)):
        if e.get("what") != "count" and e["id"] not in ask.rows:
            ask.nearest(e["id"], f"{where_of(e)} keeps the wall's own layer heights: this mesher sets one layer height "
                                 "for every wall", rule=RULE_BUILT)


def where_of(e: Mapping) -> str:
    return str(e.get("where") or "the faces you picked")


def _write(ws: Path, sp: Split, solids: Mapping[str, np.ndarray], rel: str) -> None:
    from meshpipeline.cad.ingest.surface import write_ascii_solids

    dest = ws / "constant" / "triSurface" / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_ascii_solids(dest, dict(solids))
    sp.file = rel


def save(ws, sp: Split | None, **extra) -> None:
    p = Path(ws) / FILE
    if sp is None:
        p.unlink(missing_ok=True)
        return
    try:
        p.write_text(json.dumps({**sp.record(), **extra}, indent=1))
    except OSError:
        logger.warning("layers here: %s not written", FILE)


def read(ws) -> dict:
    try:
        got = json.loads((Path(ws) / FILE).read_text())
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def tell_unsplit(ask, ws) -> None:
    """A count ask the staging did not cut out (cfMesh reads the record): the reason the picked face was not found,
    else that it could not be set apart - never silent, never every wall."""
    from meshpipeline.engines import cfd_picked as CP
    got = CP.read(ws)
    for e in count_entries(getattr(ask, "req", None)):
        if e["id"] in ask.rows:
            continue
        r = got.get(str(e["id"])) or {}
        ask.not_here(e["id"], r.get("gone") or f"no wall of the staged surface lies on {where_of(e)} (it may not "
                                               "touch the flow: pick a face the fluid wets)", rule=RULE_BUILT)


def _none_found(ask, ids) -> None:
    for eid in ids:
        e = next((x for x in count_entries(ask.req) if str(x["id"]) == str(eid)), {})
        ask.not_here(eid, f"no wall of the staged surface lies on {where_of(e)} (it may not touch the flow: pick a "
                          "face the fluid wets)", rule=RULE_BUILT)


def split_surface(ask, ws, stl: Path, surface_name: str, regions=None, *, box=None, walls=None,
                  rel: str | None = None, in_place: bool = False) -> Split | None:
    """CFDREQ-64 on a staged surface file: its wall triangles on the picked faces cut into regions of their own,
    written to constant/triSurface/<SUBDIR>/<surface_name>.stl (`in_place`: over `stl` itself, cfMesh's geom.stl),
    recorded beside the case. `regions`: the solids the file names (None or empty: one solid, named `surface_name`).
    None - and every count row told why - when nothing was cut. Never raises."""
    ws = Path(ws)
    save(ws, None)
    if ask is None:
        return None
    tell_heights(ask)
    if not count_entries(ask.req):
        return None
    try:
        picks = _picks(ask, ws, box)
        if not picks:
            return None
        from meshpipeline.cad.stl_io import read_stl_solids
        solids = read_stl_solids(Path(stl))
        if not regions:
            allt = [t for v in solids.values() for t in v]
            solids = {surface_name: allt}
        got = split(solids, picks, walls=walls)
        if got is None:
            _none_found(ask, [eid for eid, _t in picks])
            return None
        out, sp = got
        for eid, _t in picks:
            if eid not in sp.by_entry:
                _none_found(ask, [eid])
        if in_place:
            from meshpipeline.cad.ingest.surface import write_ascii_solids
            write_ascii_solids(Path(stl), dict(out))
            sp.file = Path(stl).name
        else:
            _write(ws, sp, out, rel or f"{SUBDIR}/{surface_name}.stl")
        save(ws, sp, surface=surface_name)
        logger.info("layers here: %s cut into %s (%s)", surface_name, sp.picked, RULE_BUILT)
        return sp
    except Exception:  # noqa: BLE001 - one bad spot never ends a run: the picked faces keep the wall's layers, told
        logger.warning("layers here: the wall was not split on the picked faces", exc_info=True)
        for e in count_entries(ask.req):
            if e["id"] not in ask.rows:
                ask.nearest(e["id"], f"{where_of(e)} keeps the wall's own layers: the faces could not be set apart on "
                                     "this run", rule=RULE_BUILT)
        save(ws, None)
        return None


# -- the counts ----------------------------------------------------------------------------------------------------

def counts(ask, sp: Split, base: Mapping[str, int] | None = None, *, default: int | None = None) -> dict[str, int]:
    """The layer count of every region of the split: each picked region the count its entry asks (the plan's own on
    its source when it names none - DEFAULT_COUNT on a wall the plan gives none); every other region its `base`
    count, none at all when an entry says "only". `default`: the plan's count where `base` names a region not."""
    base = {str(k): int(v) for k, v in (base or {}).items()}
    plan = int(default if default is not None else DEFAULT_COUNT)
    ents = {str(e["id"]): e for e in count_entries(ask.req)}
    out: dict[str, int] = {}
    only = any(e.get("only") for eid, e in ents.items() if eid in sp.by_entry)
    for r in sp.names:
        if r in sp.source:
            continue
        out[r] = 0 if only else int(base.get(r, plan))
    for eid, regs in sp.by_entry.items():
        e = ents.get(eid) or {}
        for r in regs:
            n = e.get("count")
            if n is None:
                had = int(base.get(sp.source[r], plan))
                n = had if had > 0 else DEFAULT_COUNT
            out[r] = max(0, int(n))
    return out


def told(ask, sp: Split, got: Mapping[str, int], ws, *, engine_words: str = "") -> None:
    """Each entry's row, as built: its count on its own patch, what the rest of the wall keeps."""
    from meshpipeline.engines import cfd_picked as CP
    files = CP.read(ws)
    rest = [int(got[r]) for r in sp.names if r not in sp.source and r in got]
    rest_n = max(rest) if rest else 0
    for e in count_entries(ask.req):
        regs = sp.by_entry.get(str(e["id"]))
        if not regs or e["id"] in ask.rows:
            continue
        n = int(got.get(regs[0], 0))
        where = where_of(e)
        head = f"{n} layer{'' if n == 1 else 's'} on {where}" if n else f"no layers on {where}"
        if e.get("count") is None and n:
            head += " (the wall's own count)" if rest_n == n else " (the count this mesher uses where none is given)"
        tail = ("; none on the rest of the wall" if any(x.get("only") for x in count_entries(ask.req))
                else f"; the rest of the wall keeps {rest_n}")
        ask.done(e["id"], f"{head}, set on those faces alone{engine_words}{tail}", rule=RULE_BUILT,
                 picked=(files.get(str(e["id"])) or {}).get("file"), regions=list(regs), count=n, rest=rest_n,
                 only=bool(e.get("only")))


def snappy_counts(text: str, got: Mapping[str, int]) -> str:
    """The dict's layers block with each region's count as decided (after snappy_dict, which rewrites the counts of
    the whole wall); addLayers on when any region has a layer."""
    out = text
    for r, n in got.items():
        pat = re.compile(rf"(\b{re.escape(r)}\s*\{{\s*nSurfaceLayers\s+)\d+(\s*;)")
        if pat.search(out):
            out = pat.sub(rf"\g<1>{int(n)}\g<2>", out, count=1)
    if any(int(n) > 0 for n in got.values()):
        out = re.sub(r"\baddLayers\s+false\s*;", "addLayers true;", out, count=1)
    return out


def layers_of(text: str, region: str) -> int | None:
    m = re.search(rf"\b{re.escape(region)}\s*\{{\s*nSurfaceLayers\s+(\d+)\s*;", text)
    return int(m.group(1)) if m else None


def resolve_defaults(ask, sp: Split, got: dict[str, int], text: str) -> dict[str, int]:
    """After snappy_dict: an entry with no number takes the count the rest of the wall really has now (a y+ stack
    may have changed it), DEFAULT_COUNT where that is none."""
    rest = [layers_of(text, r) for r in sp.names if r not in sp.source]
    rest_n = max([n for n in rest if n is not None] or [0])
    out = dict(got)
    for e in count_entries(ask.req):
        if e.get("count") is None:
            for r in sp.by_entry.get(str(e["id"])) or ():
                out[r] = rest_n if rest_n > 0 else DEFAULT_COUNT
    return out


def fold_patches(sp: Split, target_of=None) -> dict[str, list[str]]:
    """{wall it is folded into: [its patches]} - each picked region folded into the region it was cut from (or what
    `target_of` maps that region to), the target's own patch first when the split kept one."""
    target_of = target_of or (lambda r: r)
    out: dict[str, list[str]] = {}
    for r, src in sp.source.items():
        t = str(target_of(src))
        lst = out.setdefault(t, [t] if t in sp.names else [])
        if src != t and src in sp.names and src not in lst:
            lst.append(src)
        lst.append(r)
    return out


def create_patch_entries(folds: Mapping[str, list[str]], wall_type: str = "wall") -> str:
    return " ".join(f"{{ name {t}; patchInfo {{ type {wall_type}; }} constructFrom patches; patches ({' '.join(ps)}); }}"
                    for t, ps in folds.items())


def write_create_patch(ws, folds: Mapping[str, list[str]], header: str) -> None:
    (Path(ws) / "system").mkdir(parents=True, exist_ok=True)
    (Path(ws) / "system" / "createPatchDict").write_text(
        header + "pointSync false;\n" + f"patches ( {create_patch_entries(folds)} );\n")


def folds(ws) -> bool:
    """Whether this case's picked layer patches are to be folded back after meshing (cfMesh's createPatch step)."""
    rec = read(ws)
    return bool(rec.get("source")) and (Path(ws) / "system" / "createPatchDict").exists()


def fold_review(ws, solids: dict) -> dict:
    """The review surface's solids with each picked region drawn as the wall it was folded into, once the delivered
    boundary no longer carries it (as engines/snappy/finalize.folded_class_regions does for the class regions)."""
    rec = read(ws)
    src = rec.get("source") or {}
    if not src or not isinstance(solids, dict):
        return solids
    try:
        from meshpipeline.engines import cfd_picked as CP
        present = set(CP._boundary(Path(ws)))
    except Exception:  # noqa: BLE001
        present = set()
    if not present:
        return solids
    for r, s in src.items():
        if r in solids and r not in present:
            solids.setdefault(str(s), [])
            solids[str(s)] = list(solids[str(s)]) + list(solids.pop(r))
    return solids


def cfmesh_entries(sp: Split, got: Mapping[str, int], *, ratio: float, first_line: str) -> str:
    """meshDict's patchBoundaryLayers entries for the picked patches (a count of 0: no entry - cfMesh adds a layer
    only to a patch it names); allowedDiscontinuity 1, so the count may change at the patch's border."""
    return "".join(f"        {r}\n        {{ nLayers {int(got[r])}; thicknessRatio {ratio:g};{first_line} "
                   "allowedDiscontinuity 1; }\n" for r in sp.source if int(got.get(r, 0)) > 0)


def from_record(ws) -> Split | None:
    rec = read(ws)
    if not rec.get("source"):
        return None
    return Split(names=[str(n) for n in rec.get("names") or []], source={str(k): str(v) for k, v in rec["source"].items()},
                 by_entry={str(k): [str(x) for x in v] for k, v in (rec.get("by_entry") or {}).items()},
                 file=str(rec.get("file") or ""), areas=dict(rec.get("areas") or {}))


# -- the meshers with one stack for every wall ----------------------------------------------------------------------

def not_built(engine: str) -> dict:
    """The plan row of an ask no step of `engine` took (Ask.write)."""
    if engine in NO_LAYER_ENGINES:
        return {"status": "not_applied", "built": "this mesher makes no boundary layers"}
    return {"status": "nearest", "built": "this mesher sets one layer stack for every wall: the faces you picked get "
                                          "the same layers as the rest", "rule": RULE_BUILT}


# -- the measure ---------------------------------------------------------------------------------------------------

def faces_on(case, picked: str) -> tuple[np.ndarray, np.ndarray] | None:
    """(the wall faces of the built mesh lying on picked_<n>.stl, the rest of the wall's faces) as global face ids;
    a face lies on it when its centre is within half its own width of the picked surface and its normal within
    NORMAL_DEG of the picked triangle's there. None when not measurable."""
    from scipy.spatial import cKDTree

    from meshpipeline.engines import cfd_cell_measures as CM
    from meshpipeline.engines import cfd_picked as CP

    case = Path(case)
    bnd = CP._boundary(case)
    t = CP.triangles(case, picked)
    if not bnd or t is None:
        return None
    try:
        m = CM.read(case)
    except Exception:  # noqa: BLE001 - not measured, never a failed run
        return None
    if m is None:
        return None
    rows = [(s, k) for s, k, ty in bnd.values() if ty == "wall"]
    idx = np.concatenate([np.arange(s, s + k) for s, k in rows]) if rows else np.zeros(0, dtype=np.int64)
    if not len(idx):
        return None
    P, V, first, size = m["points"], m["verts"], m["start"], m["size"]
    sub = {"points": P, "verts": np.concatenate([V[first[f]:first[f] + size[f]] for f in idx]), "size": size[idx]}
    sub["start"] = np.cumsum(sub["size"]) - sub["size"]
    ctr, Sf = CM._faces(sub)
    A = np.linalg.norm(Sf, axis=1)
    nrm = Sf / np.maximum(A, 1e-300)[:, None]
    w = np.sqrt(A)
    tol = 0.5 * float(np.median(w))
    a, b, c = t[:, 0], t[:, 1], t[:, 2]
    area = float(0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1).sum())
    h = max(0.5 * tol, math.sqrt(SAMPLE_DENSITY * area / MAX_SAMPLES) if area > 0 else 0.0, 1e-12)
    pts, pn = _samples(t, h)
    d, i = cKDTree(pts).query(ctr, distance_upper_bound=max(tol, h))
    on = np.isfinite(d)
    sel = np.flatnonzero(on)
    if len(sel):
        on[sel] = np.abs((nrm[sel] * pn[i[sel]]).sum(axis=1)) >= math.cos(math.radians(NORMAL_DEG))
    return idx[on], idx[~on]


def _median_count(fig: Mapping) -> int:
    """The area-weighted median layer count of a census entry (its layers_by_area)."""
    spread = sorted((int(k), float(v)) for k, v in (fig.get("layers_by_area") or {}).items())
    acc = 0.0
    for k, v in spread:
        acc += v
        if acc >= 0.5 - 1e-9:
            return k
    return spread[-1][0] if spread else 0


def measure(case, picked: str, n_asked: int) -> dict | None:
    """CFDREQ-65: the layers the built mesh has on the picked faces and on the rest of the wall: {"faces",
    "median", "full_share" (area with every layer asked), "any_share" (area with a layer), "rest_median",
    "rest_any_share"}. None when not measurable."""
    from meshpipeline.engines.layer_census import census

    got = faces_on(case, picked)
    if got is None:
        return None
    on, rest = got
    if len(on) < MIN_FACES:
        return {"faces": int(len(on))}
    want = max(1, int(n_asked))
    sets = {"on": on, **({"rest": rest} if len(rest) else {})}
    per, _why = census(Path(case) / "constant" / "polyMesh", want, sets)
    f_on = per.get("on")
    if not f_on:
        return None
    out = {"faces": int(len(on)), "median": _median_count(f_on), "full_share": float(f_on["area_with_full_layers"]),
           "any_share": float(f_on["area_with_any_layer"]), "area_m2": float(f_on.get("area_m2") or 0.0)}
    # the stack as built on the picked faces: first layer, growth (second layer over the first), depth
    for key, src in (("first_m", "first_layer_m"), ("growth", "growth"), ("stack_m", "stack_m")):
        if f_on.get(src) is not None:
            out[key] = float(f_on[src])
    f_rest = per.get("rest")
    if f_rest:
        out.update(rest_median=_median_count(f_rest), rest_any_share=float(f_rest["area_with_any_layer"]))
    return out


def report_row(workspace, req: Mapping, row: Mapping, p: Mapping) -> dict | None:
    """CFDREQ-65: the row on the built mesh. N layers asked: met when at least half the picked faces' area has all
    N (the median is N or more); none asked: met when at most NONE_SHARE of it has a layer; "only": the rest of the
    wall bare too. Told with the numbers. None when the place was not measured."""
    e = next((x for x in req.get(KEY) or () if str(x.get("id")) == str(row["id"])), None)
    if e is None or not p.get("picked"):
        return None
    n = int(p["count"]) if p.get("count") is not None else int(e.get("count") or 0)
    got = measure(workspace, str(p["picked"]), n)
    if got is None:
        return None
    where = where_of(e)
    if got.get("faces", 0) < MIN_FACES or "median" not in got:
        return {"applied": False, "met": None,
                "delivered": f"not applied - no wall of the built mesh lies on {where} (it may not touch the flow: "
                             "pick a face the fluid wets)"}
    pct = lambda s: f"{100.0 * float(s):.0f}%"  # noqa: E731
    rest = (f"; the rest of the wall has {got['rest_median']} (median)" if "rest_median" in got else "")
    if n > 0:
        met = got["median"] >= n
        said = (f"{got['median']} layers on {where} (median); all {n} on {pct(got['full_share'])} of it{rest}")
    else:
        met = got["any_share"] <= NONE_SHARE
        said = f"layers on {pct(got['any_share'])} of {where}{rest}"
    if p.get("only") and "rest_any_share" in got:
        met = met and got["rest_any_share"] <= NONE_SHARE
    status_nearest = p.get("status") == "nearest"
    return {"applied": bool(met) or not status_nearest, "met": bool(met),
            "delivered": said if met else f"not fully met - {said}", "measured": got, "rule": RULE_MEASURED}


__all__ = ["DEFAULT_COUNT", "ENGINES", "FIELD", "FILE", "KEY", "RULE_BUILT", "RULE_MEASURED", "SUBDIR", "SUFFIX", "Split",
           "asked_words", "cfmesh_entries", "count_entries", "counts", "entries", "faces_on", "fold_patches",
           "fold_review", "folds", "from_record", "measure", "not_built", "on_picked", "read", "report_row",
           "resolve_defaults", "save", "scope", "snappy_counts", "split", "split_surface", "tell_heights", "tell_unsplit",
           "told",
           "write_create_patch"]
