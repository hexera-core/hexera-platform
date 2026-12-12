# Responsibility: RESULT-7 - count a delivered mesh's elements against each solver's own default limits (contracts/solver_limits), exactly, on the worker, with the worst places of each check - so "Check against: Nastran" on the result screen shows true counts and jumps, never an estimate.
# Boundaries: measures and counts only; judges nothing (the run's verdict stays on the limits it was judged with). Pure numpy over the mesh arrays the viewer surface is built from; never raises into the view (callers swallow).
# Collaborates with: contracts/solver_limits.py (the table), engines/solid_shape.element_measures and engines/shell_quality.quad_measures / tria_measures (the figures), render/face_quality.py (a flow mesh's arrays), engines/gmsh/spec.py (attaches an FEA mesh's), console viewer/result_panel.js.
"""SOLVER CHECKS.

`{"solvers": [{"key", "name", "elements_past", "checks": [{key, element, elements, words, figure, op, limit, unit,
past, of, worst, places: {worst: [[x, y, z, value], ...]}, metric?, source}]}]}` - one entry per solver with at least
one check that applies to the mesh's elements. `past` is the true count; `places` the worst `WORST_CAP` past the
limit, worst first; `elements_past` the elements past any of the solver's checks, each once (an FEA mesh's).

AT THE LIMIT (contracts/solver_limits): a value within one part in a million of a limit is at it - met at a strict
limit, past at an inclusive one; a plate at a Nastran limit is past, as the shell's own row judges it
(engines/shell_quality.solver_past, SHMESH-89e).
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

import numpy as np

from meshpipeline.contracts.solver_limits import (
    CFD_SOLVERS,
    ELEMENT_WORDS,
    FEA_SOLVERS,
    NOT_JUDGED,
    SOLVERS,
    at_limit,
    checks_for,
)

#: the most elements counted against the solvers' limits (the whole-mesh FEA measure's own cap); past it the
#: choice is not offered
MAX_ELEMENTS = 5_000_000
WORST_CAP = 500
_KINDS = {"tet": "CTETRA", "hex": "CHEXA", "wedge": "CPENTA", "pyr": "CPYRAM"}
_UNITS = {"min_angle": "°", "max_angle": "°", "skew_deg": "°", "non_ortho": "°"}


def _past(v: np.ndarray, op: str, limit: float) -> np.ndarray:
    e = at_limit(limit)                       # a value AT the limit (to one part in a million) is judged as at it
    with np.errstate(invalid="ignore"):
        got = {"<": v < limit - e, "<=": v <= limit + e, ">": v > limit + e, ">=": v >= limit - e}[op]
    return got & np.isfinite(v)


def _plate_nastran_past(v: np.ndarray, op: str, limit: float) -> np.ndarray:
    """A plate past a Nastran limit as the shell's own row counts it: within its margin of the limit is past."""
    from meshpipeline.engines.shell_quality import solver_past
    with np.errstate(invalid="ignore"):
        return solver_past(v, "<=" if op == ">" else ">=", limit) & np.isfinite(v)


def _check(solver_row: tuple, v: np.ndarray, centres: Callable[[np.ndarray], np.ndarray],
           past: np.ndarray | None = None) -> dict:
    element, figure, op, limit, words, source = solver_row
    v = np.asarray(v, dtype=np.float64)
    past = _past(v, op, limit) if past is None else past
    ix = np.flatnonzero(past)
    low = op.startswith("<")
    fin = v[np.isfinite(v)]
    worst_v = (float(fin.min()) if low else float(fin.max())) if len(fin) else None
    places: list = []
    if len(ix):
        order = ix[np.argsort(v[ix] if low else -v[ix], kind="stable")][:WORST_CAP]
        c = np.asarray(centres(order), dtype=np.float64)
        places = [[round(float(x), 6), round(float(y), 6), round(float(z), 6), round(float(val), 6)]
                  for (x, y, z), val in zip(c, v[order], strict=False)]
    one, many = ELEMENT_WORDS[element]
    return {"key": f"{element}:{figure}:{op}{limit:g}", "element": one, "elements": many, "words": words,
            "figure": figure, "op": op, "limit": float(limit), "unit": _UNITS.get(figure, ""),
            "past": int(len(ix)), "of": int(len(v)),
            "worst": None if worst_v is None else round(worst_v, 6), "places": {"worst": places}, "source": source}


def _out(by_solver: Mapping[str, list]) -> dict | None:
    solvers = [{"key": k, "name": SOLVERS[k], "checks": c, "not_judged": NOT_JUDGED.get(k, "")}
               for k, c in by_solver.items() if c]
    return {"solvers": solvers} if solvers else None


# ------------------------------------------------------------------------------------ figures ----

def _tria_shape_factor(p: np.ndarray) -> np.ndarray:
    """Abaqus's: the area over that of an equilateral triangle with the same circumradius (1 best, 0 flat)."""
    a = np.linalg.norm(p[:, 1] - p[:, 0], axis=1)
    b = np.linalg.norm(p[:, 2] - p[:, 1], axis=1)
    c = np.linalg.norm(p[:, 0] - p[:, 2], axis=1)
    area = 0.5 * np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = a * b * c / (4.0 * area)
        out = area / (0.75 * np.sqrt(3.0) * r * r)
    return np.where(area > 0, out, 0.0)


def _tet_shape_factor(p: np.ndarray) -> np.ndarray:
    """Abaqus's: the volume over that of an equilateral tetrahedron with the same circumradius."""
    a, b, c = p[:, 1] - p[:, 0], p[:, 2] - p[:, 0], p[:, 3] - p[:, 0]
    six_v = np.einsum("ij,ij->i", a, np.cross(b, c))
    num = (np.einsum("ij,ij->i", a, a)[:, None] * np.cross(b, c) + np.einsum("ij,ij->i", b, b)[:, None] * np.cross(c, a)
           + np.einsum("ij,ij->i", c, c)[:, None] * np.cross(a, b))
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.linalg.norm(num, axis=1) / (2.0 * np.abs(six_v))
        out = (np.abs(six_v) / 6.0) / (8.0 * np.sqrt(3.0) / 27.0 * r ** 3)
    return np.where(six_v != 0, out, 0.0)


def _solid_figures(P: np.ndarray, conn: np.ndarray, element: str) -> dict[str, np.ndarray]:
    from meshpipeline.engines.solid_shape import element_measures
    m = element_measures(P, conn, _KINDS[element])
    with np.errstate(invalid="ignore"):
        if element == "tet":
            lo, hi = m["min_angle_tria"], m["max_angle_tria"]
        elif element == "hex":
            lo, hi = m["min_angle_quad"], m["max_angle_quad"]
        else:
            lo, hi = np.fmin(m["min_angle_quad"], m["min_angle_tria"]), np.fmax(m["max_angle_quad"], m["max_angle_tria"])
    out = {"aspect": m["aspect"], "scaled_jacobian": m["scaled_jacobian"], "warp_cos": m["warp_cos"],
           "min_angle": lo, "max_angle": hi}
    if element == "tet":
        out["shape_factor"] = _tet_shape_factor(P[conn[:, :4]])
    return out


def _plate_figures(P: np.ndarray, els: np.ndarray, element: str) -> dict[str, np.ndarray]:
    from meshpipeline.engines.shell_quality import quad_measures, tria_measures
    if element == "quad":
        m = quad_measures(P, els)
        return {"aspect": m["aspect"], "skew_deg": m["skew_deg"], "taper": m["taper"], "warp_coef": m["warp_coef"],
                "min_angle": m["min_angle_quad"], "max_angle": m["max_angle_quad"]}
    m = tria_measures(P, els)
    return {"aspect": m["aspect"], "skew_deg": m["skew_deg"], "min_angle": m["min_angle_tria"],
            "max_angle": m["max_angle_tria"], "shape_factor": _tria_shape_factor(P[els])}


# ------------------------------------------------------------------------------------ meshes ----

def fea(points, *, solids: Sequence[tuple[str, np.ndarray]] = (), plates: Sequence[tuple[str, np.ndarray]] = ()
        ) -> dict | None:
    """An FEA mesh's checks: `solids` [(element, 0-based connectivity)] of "tet" (4 or 10 nodes, read at its
    corners), "hex", "wedge"; `plates` [(element, 0-based corners)] of "quad", "tria". None past MAX_ELEMENTS or
    with nothing a solver's table reads."""
    P = np.asarray(points, dtype=np.float64)
    groups = [(e, np.asarray(c, dtype=np.int64)) for e, c in list(solids) + list(plates) if len(c)]
    groups = [(e, c[:, :4] if e == "tet" else c) for e, c in groups]
    if not groups or sum(len(c) for _e, c in groups) > MAX_ELEMENTS:
        return None
    figs = {}
    for e, c in groups:
        f = _solid_figures(P, c, e) if e in _KINDS else _plate_figures(P, c, e)
        if e in figs:                                  # two blocks of one kind: one count
            prev_c, prev_f = figs[e]
            figs[e] = (np.concatenate([prev_c, c]), {k: np.concatenate([prev_f[k], f[k]]) for k in f})
        else:
            figs[e] = (c, f)
    by: dict[str, list] = {}
    each: dict[str, int] = {}
    for solver in FEA_SOLVERS:
        rows = []
        hit: dict[str, np.ndarray] = {}
        for row in checks_for(solver):
            element, figure = row[0], row[1]
            if element not in figs or figure not in figs[element][1]:
                continue
            c, f = figs[element]
            v = np.asarray(f[figure], dtype=np.float64)
            plate = solver == "nastran" and element in ("quad", "tria")
            past = _plate_nastran_past(v, row[2], row[3]) if plate else _past(v, row[2], row[3])
            hit[element] = hit.get(element, np.zeros(len(v), bool)) | past
            rows.append(_check(row, v, lambda ix, c=c: P[c[ix]].mean(axis=1), past))
        by[solver] = rows
        each[solver] = int(sum(int(h.sum()) for h in hit.values()))
    out = _out(by)
    for s in (out or {}).get("solvers", ()):
        s["elements_past"] = each[s["key"]]
    return out


def cfd(*, non_ortho: np.ndarray, skewness: np.ndarray, aspect_ratio: np.ndarray, face_centres: np.ndarray,
        cell_centres: np.ndarray) -> dict | None:
    """A flow mesh's checks, from render/face_quality's arrays: `non_ortho` per internal face (the first ones of
    `face_centres`), `skewness` per face, `aspect_ratio` per cell."""
    fc, cc = np.asarray(face_centres), np.asarray(cell_centres)
    values = {"non_ortho": (np.asarray(non_ortho), fc), "skewness": (np.asarray(skewness), fc),
              "aspect_ratio": (np.asarray(aspect_ratio), cc)}
    by: dict[str, list] = {}
    for solver in CFD_SOLVERS:
        rows = []
        for row in checks_for(solver):
            v, at = values[row[1]]
            got = _check(row, v, lambda ix, at=at: at[ix])
            got["metric"] = row[1]                    # the same figure the heatmap colours by
            rows.append(got)
        by[solver] = rows
    return _out(by)


def attach_fea(fields: dict | None, mesh: Mapping | None, *, shell: bool) -> None:
    """Add `solver_checks` to an FEA mesh's `quality_fields` (read_msh's by-face form): a model's solid elements
    from its `cells`, a solid's tetrahedra from its `tets`, a shell's plates from its drawn polygons (only when no
    solid element is in the mesh: a model's drawn faces are then the skin of solids)."""
    if not isinstance(fields, dict) or not mesh:
        return
    kinds = {4: "tet", 10: "tet", 8: "hex", 6: "wedge", 5: "pyr", 13: "pyr"}
    cells = [np.asarray(c) for c in (mesh.get("cells") or ()) if len(c)]
    solids = [(kinds[c.shape[1]], c) for c in cells if c.ndim == 2 and c.shape[1] in kinds]
    if not cells and mesh.get("tets"):
        solids = [("tet", np.asarray(t)) for t in mesh["tets"] if len(t)]
    plates: list = []
    if shell and not cells:
        polys = [p for _n, ps in (mesh.get("patches") or ()) for p in ps]
        q = [p for p in polys if len(p) == 4]
        t = [p for p in polys if len(p) == 3]
        plates = [("quad", np.asarray(q, dtype=np.int64).reshape(-1, 4)), ("tria", np.asarray(t, dtype=np.int64).reshape(-1, 3))]
    got = fea(mesh["points"], solids=solids, plates=plates)
    if got:
        fields["solver_checks"] = got


__all__ = ["MAX_ELEMENTS", "WORST_CAP", "attach_fea", "cfd", "fea"]
