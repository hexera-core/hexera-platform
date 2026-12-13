# Responsibility: THE SHAPE OF THE SOLID ELEMENTS OF AN ANALYSIS MODEL (NOTE-spec19): every brick, wedge, tetrahedron and pyramid measured (scaled Jacobian at its corners, edge ratio, the corner angles and the warp of its faces) against written limits and Nastran's own GEOMCHECK defaults, with the worst element's place. Before it a model of bricks was told "passed" on positive volumes alone.
# Boundaries: pure numpy over plain arrays (millimetres); changes nothing, fails nothing. Straight-sided elements: a 10-node tetrahedron is measured on its 4 corners. Plate elements are not measured here.
# Collaborates with: engines/model_deck.py (the model's blocks), engines/model_route.py (measures the model it built into the run's record), engines/shell_delivery.py (the verdict rows and the check's words).
from __future__ import annotations

import math
from collections.abc import Mapping

import numpy as np

from meshpipeline.contracts.solver_limits import AT_PART, is_past, nastran_geomcheck

RULE = "NOTE-spec19"

BRICKS = ("CHEXA", "CPENTA")
REST = ("CTETRA", "CPYRAM")
KINDS = (*BRICKS, *REST)
_CORNER_NODES = {"CHEXA": 8, "CPENTA": 6, "CTETRA": 4, "CPYRAM": 5}

#: each corner's three edges (to these nodes), right-handed for an element numbered the Nastran way: the corner's
#: Jacobian is e1 . (e2 x e3)
_CORNERS = {
    "CHEXA": ((0, 1, 3, 4), (1, 2, 0, 5), (2, 3, 1, 6), (3, 0, 2, 7), (4, 7, 5, 0), (5, 4, 6, 1), (6, 5, 7, 2),
              (7, 6, 4, 3)),
    "CPENTA": ((0, 1, 2, 3), (1, 2, 0, 4), (2, 0, 1, 5), (3, 5, 4, 0), (4, 3, 5, 1), (5, 4, 3, 2)),
    "CTETRA": ((0, 1, 2, 3), (1, 2, 0, 3), (2, 0, 1, 3), (3, 0, 2, 1)),
    # a pyramid's four base corners (its apex has four edges)
    "CPYRAM": ((0, 1, 3, 4), (1, 2, 0, 4), (2, 3, 1, 4), (3, 0, 2, 4)),
}
#: what a perfect element's corner reads before scaling: 1 over it scales the figure so a perfect element is 1
_PERFECT = {"CHEXA": 1.0, "CPENTA": math.sqrt(3.0) / 2.0, "CTETRA": 1.0 / math.sqrt(2.0), "CPYRAM": 1.0 / math.sqrt(2.0)}
_EDGES = {
    "CHEXA": ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)),
    "CPENTA": ((0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)),
    "CTETRA": ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)),
    "CPYRAM": ((0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (1, 4), (2, 4), (3, 4)),
}
_QUADS = {
    "CHEXA": ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)),
    "CPENTA": ((0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)),
    "CTETRA": (),
    "CPYRAM": ((0, 1, 2, 3),),
}
_TRIAS = {
    "CHEXA": (),
    "CPENTA": ((0, 2, 1), (3, 4, 5)),
    "CTETRA": ((0, 1, 2), (0, 1, 3), (1, 2, 3), (0, 2, 3)),
    "CPYRAM": ((0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)),
}

#: (key, label, the kinds it is read on, op, limit, source). Notes, never blockers: validity (a corner Jacobian not
#: above zero) is what blocks. The face figures are the plate targets (engines/shell_quality.LIMITS) read on a solid's
#: own faces, so a brick's face is held to what a plate quad is.
LIMITS: tuple[tuple[str, str, tuple[str, ...], str, float, str], ...] = (
    ("scaled_jacobian_brick", "Worst hexahedron or wedge, scaled Jacobian at its corners (1 is a perfect element)", BRICKS,
     ">=", 0.5, "Verdict library, acceptable range for hexahedra and wedges (0.5 to 1)"),
    ("scaled_jacobian_tet", "Worst tetrahedron or pyramid, scaled Jacobian at its corners (1 is a perfect element)",
     REST, ">=", 0.2, "Cubit/Verdict acceptable range for tetrahedra (0.2 to 1)"),
    ("aspect", "Hexahedron or wedge, longest edge over shortest edge", BRICKS, "<=", 5.0, "Femap / industry target"),
    ("min_angle_quad", "Smallest corner angle of a four-sided face (degrees)", KINDS, ">=", 45.0,
     "industry target, as for a plate quad (GEOMCHECK Q4_IAMIN 30)"),
    ("max_angle_quad", "Largest corner angle of a four-sided face (degrees)", KINDS, "<=", 135.0,
     "industry target, as for a plate quad (GEOMCHECK Q4_IAMAX 150)"),
    ("min_angle_tria", "Smallest corner angle of a three-sided face (degrees)", KINDS, ">=", 20.0,
     "industry target, as for a plate triangle"),
    ("max_angle_tria", "Largest corner angle of a three-sided face (degrees)", KINDS, "<=", 120.0,
     "industry target, as for a plate triangle (GEOMCHECK T3_IAMAX 160)"),
    ("warp_deg", "Warp of a four-sided face (degrees)", KINDS, "<=", 10.0,
     "industry target, as for a plate quad (5 is good, 10 the note)"),
)
#: the figure each LIMITS key reads (element_measures)
_FIGURE = {"scaled_jacobian_brick": "scaled_jacobian", "scaled_jacobian_tet": "scaled_jacobian"}
#: the result header's worst-element row (ui/js/viewer/result_panel.js WORST_ELEMENT reads this key)
HEADER_KEY = "fea_min_scaled_jacobian"
ROW_KEYS = {"scaled_jacobian_brick": HEADER_KEY}

#: MSC Nastran's own GEOMCHECK defaults for solids: (kind, figure, past when, limit, test name) - THE ONE NASTRAN TABLE
#: (contracts/solver_limits.nastran_geomcheck), the same rows the "Check against: Nastran" view counts. The pyramid
#: rows (PYR_AR, PYR_DETJ, PYR_WARP) are our reading, judged as they always were here: see the table's PYRAMIDS note.
_NASTRAN_KIND = {"tet": "CTETRA", "hex": "CHEXA", "wedge": "CPENTA", "pyr": "CPYRAM"}
NASTRAN_LIMITS = tuple((_NASTRAN_KIND[el], fig, op, lim, name)
                       for el, fig, op, lim, name, _src in nastran_geomcheck() if el in _NASTRAN_KIND)


def _nastran_past(v: np.ndarray, op: str, limit: float) -> np.ndarray:
    """Past one of Nastran's limits, a value AT it judged as at it (contracts/solver_limits.is_past)."""
    with np.errstate(invalid="ignore"):
        return np.asarray(is_past(op, np.asarray(v, float), limit), bool)


def _unit(v: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    n = np.linalg.norm(v, axis=-1)
    return v / np.where(n > 0, n, 1.0)[..., None], n


def _face_angles(p: np.ndarray, faces: tuple) -> tuple[np.ndarray, np.ndarray]:
    """Smallest and largest corner angle (degrees) over these faces of each element; (nan, nan) with no face."""
    if not faces:
        nan = np.full(len(p), np.nan)
        return nan, nan
    lo = np.full(len(p), np.inf)
    hi = np.full(len(p), -np.inf)
    for f in faces:
        k = len(f)
        for i in range(k):
            a, _ = _unit(p[:, f[(i + 1) % k]] - p[:, f[i]])
            b, _ = _unit(p[:, f[(i - 1) % k]] - p[:, f[i]])
            ang = np.degrees(np.arccos(np.clip(np.einsum("ij,ij->i", a, b), -1.0, 1.0)))
            lo, hi = np.minimum(lo, ang), np.maximum(hi, ang)
    return lo, hi


def _warp_cos(p: np.ndarray, quads: tuple) -> np.ndarray:
    """The smallest cosine between the normals at opposite corners of a four-sided face (1 is flat); nan with none."""
    if not quads:
        return np.full(len(p), np.nan)
    worst = np.ones(len(p))
    for f in quads:
        n = [_unit(np.cross(p[:, f[(i + 1) % 4]] - p[:, f[i]], p[:, f[(i - 1) % 4]] - p[:, f[i]]))[0] for i in range(4)]
        for a, b in ((0, 2), (1, 3)):
            worst = np.minimum(worst, np.einsum("ij,ij->i", n[a], n[b]))
    return np.clip(worst, -1.0, 1.0)


def faces_of(kind: str) -> tuple[tuple[int, ...], ...]:
    """The faces of an element of one kind, as corner positions: its four-sided faces, then its three-sided ones."""
    return (*_QUADS[kind], *_TRIAS[kind])


def element_measures(x: np.ndarray, conn: np.ndarray, kind: str) -> dict[str, np.ndarray]:
    """Per element of one kind (conn: 0-based node rows): scaled_jacobian (the smallest corner Jacobian over the
    product of the corner's three edge lengths, scaled so a perfect element is 1; zero or less is a folded or flat
    element), aspect (longest edge over shortest), min/max_angle_quad, min/max_angle_tria (degrees; nan where the
    element has no such face), warp_deg and warp_cos of its four-sided faces."""
    p = np.asarray(x, float)[np.asarray(conn)[:, :_CORNER_NODES[kind]]]
    sj = np.full(len(p), np.inf)
    for c, i, j, k in _CORNERS[kind]:
        e1, e2, e3 = p[:, i] - p[:, c], p[:, j] - p[:, c], p[:, k] - p[:, c]
        det = np.einsum("ij,ij->i", e1, np.cross(e2, e3))
        size = np.linalg.norm(e1, axis=1) * np.linalg.norm(e2, axis=1) * np.linalg.norm(e3, axis=1)
        sj = np.minimum(sj, np.where(size > 0, det / np.where(size > 0, size, 1.0), 0.0))
    sj = np.minimum(sj / _PERFECT[kind], 1.0)
    lengths = np.stack([np.linalg.norm(p[:, a] - p[:, b], axis=1) for a, b in _EDGES[kind]], axis=1)
    short = lengths.min(axis=1)
    aspect = np.where(short > 0, lengths.max(axis=1) / np.where(short > 0, short, 1.0), np.inf)
    q_lo, q_hi = _face_angles(p, _QUADS[kind])
    t_lo, t_hi = _face_angles(p, _TRIAS[kind])
    wc = _warp_cos(p, _QUADS[kind])
    return {"scaled_jacobian": sj, "aspect": aspect, "min_angle_quad": q_lo, "max_angle_quad": q_hi,
            "min_angle_tria": t_lo, "max_angle_tria": t_hi, "warp_cos": wc, "warp_deg": np.degrees(np.arccos(wc))}


#: how near its limit a value is AT it, as a share of the limit: for the figures told (AT_PART) and for the builder's
#: own choice between candidate meshes (CHOOSE_PART, the tighter: a candidate with cells AT a limit - a layer a fifth
#: of an element thin measures exactly 5 to 1 - loses to one with none, as it did before PLAN-hex29). AT_PART is
#: contracts/solver_limits.AT_PART (imported above), the one figure a solver's limits and a typed limit read too.
CHOOSE_PART = 1e-6


#: A LIMIT THE USER TYPED, read on a model's solid elements (engines/mesh_requirements.MEASURES and its direction):
#: the figures of element_measures it reads, the worst of them an element's value - an edge ratio and a scaled Jacobian
#: of every element, the corner angles of all its faces, the warp of its four-sided faces (none on a tetrahedron)
ASKED: dict[tuple[str, str], tuple[str, ...]] = {
    ("aspect_ratio", "<="): ("aspect",), ("jacobian", ">="): ("scaled_jacobian",),
    ("min_angle", ">="): ("min_angle_quad", "min_angle_tria"), ("max_angle", "<="): ("max_angle_quad", "max_angle_tria"),
    ("warpage", "<="): ("warp_deg",)}


def asked_values(x: np.ndarray, blocks, measure: str, op: str) -> np.ndarray | None:
    """Every solid element's value of the figure a typed limit reads (ASKED), block after block in the order of
    `blocks` [(kind, 0-based node rows)]; nan where the element has no such figure (a tetrahedron's warp). None when
    the limit reads no figure of a solid element. The report's row (engines/promises.model_limit_rows) and the result
    screen's count (engines/fea_view_quality.model_fields) read these, so they say one number."""
    figs = ASKED.get((str(measure), str(op)))
    if not figs:
        return None
    out = []
    for kind, conn in blocks:
        m = element_measures(x, conn, kind)
        v = np.full(len(conn), np.nan)
        for f in figs:
            w = np.asarray(m[f], dtype=np.float64)
            v = np.fmin(v, w) if op == ">=" else np.fmax(v, w)
        out.append(v)
    return np.concatenate(out) if out else np.zeros(0)


def _eps(limit: float, part: float = AT_PART) -> float:
    """How near its limit a value is AT it: one part in a hundred thousand (a 45 degree chamfer's own corner
    measures 135.0000001; the two cells a ring's spoke makes of a plate's square corner, PLAN-hex29, are 45 degrees
    each as laid out and measure 44.99992 once a countersink beside them has moved its rows)."""
    return float(part) * max(1.0, abs(float(limit)))


def _past(v: np.ndarray, op: str, limit: float, part: float = AT_PART) -> np.ndarray:
    v = np.asarray(v, float)
    ok = ~np.isnan(v)
    # (a value AT its limit is not past it)
    eps = _eps(limit, part)
    if op == ">=":
        return ok & (v < limit - eps)
    if op == "<=":
        return ok & (v > limit + eps)
    if op == ">":
        return ok & (v > limit + eps)
    if op == "<":
        return ok & (v < limit - eps)
    raise ValueError(op)


def measure(model) -> dict:
    """The solid elements of an analysis model (engines/model_deck.Model) measured: {"elements", "by_kind",
    "invalid" (folded or flat), "figures": {key: {"worst", "past", "op", "limit", "at" (the worst element's centre,
    mm), "body", "kind"}}, "past_any", "nastran_past": {test: count}, "within_nastran"}. {} for a model with no solid
    element."""
    x = np.asarray(model.nodes, float)
    per: list[tuple[str, str, np.ndarray, dict[str, np.ndarray]]] = []
    for b in model.blocks:
        if b.kind in KINDS and len(b.conn):
            c = np.asarray(b.conn, int) - 1
            per.append((b.kind, str(b.body), x[c[:, :_CORNER_NODES[b.kind]]].mean(axis=1), element_measures(x, c, b.kind)))
    total = sum(len(cen) for _k, _b, cen, _m in per)
    if not total:
        return {}
    by_kind: dict[str, int] = {}
    figures: dict[str, dict] = {}
    past_any = 0
    marks = [np.zeros(len(cen), bool) for _k, _b, cen, _m in per]
    for key, _label, kinds, op, limit, _source in LIMITS:
        fig = _FIGURE.get(key, key)
        best: dict | None = None
        n_past = 0
        n_of = 0
        for n, (kind, body, cen, m) in enumerate(per):
            if kind not in kinds:
                continue
            v = m[fig]
            live = ~np.isnan(v)
            if not live.any():
                continue
            n_of += int(live.sum())
            gone = _past(v, op, limit)
            n_past += int(gone.sum())
            marks[n] |= gone
            pick = int(np.nanargmin(v) if op == ">=" else np.nanargmax(v))
            worst = float(v[pick])
            if abs(worst - float(limit)) <= _eps(limit):
                # PLAN-hex18, read on dev (12 Dec): the row's worst value is compared with its limit again by the
                # verdict (contracts/decision_record.limit_met, exactly), so "measured 135, limit at most 135" was
                # listed as past with no element past. A worst value AT its limit is reported as the limit.
                worst = float(limit)
            if best is None or (worst < best["worst"] if op == ">=" else worst > best["worst"]):
                best = {"worst": worst, "at": [round(float(t), 3) for t in cen[pick]], "body": body, "kind": kind}
        if best is not None:
            # RESULT-4: `of` - how many elements the figure is read on (all of them on a model of hexahedra), so a
            # count past the limit is said of the whole mesh, never of the skin the viewer draws
            figures[key] = {**best, "past": n_past, "of": n_of, "op": op, "limit": limit}
    invalid = 0
    nastran: dict[str, int] = {}
    nastran_elements = 0
    for kind, _body, cen, m in per:
        by_kind[kind] = by_kind.get(kind, 0) + len(cen)
        invalid += int((m["scaled_jacobian"] <= 0).sum())
        any_test = np.zeros(len(cen), bool)
        for k, fig, op, limit, name in NASTRAN_LIMITS:
            if k == kind:
                gone = _nastran_past(m[fig], op, limit)
                nastran[name] = nastran.get(name, 0) + int(gone.sum())
                any_test |= gone
        nastran_elements += int(any_test.sum())
    past_any = int(sum(int(mk.sum()) for mk in marks))
    return {"rule": RULE, "elements": int(total), "by_kind": by_kind, "invalid": int(invalid), "figures": figures,
            "past_any": past_any, "past_share": past_any / total,
            "nastran_past": nastran, "nastran_elements": nastran_elements, "within_nastran": not any(nastran.values())}


def places(model, cap: int = 500) -> dict[str, dict]:
    """RESULT-4: where each row's elements past their limit are - the result's rows (`rows`), keyed as they are:
    {row key: {"past": the true count, "worst": [[x, y, z, value], ...] at most `cap`, worst first, at the element's
    centre (mm)}}, and "solid_nastran_past" the elements past any of Nastran's own checks (value: the scaled
    Jacobian). The same measures and limits as `measure`; {} for a model with no solid element. Pure."""
    x = np.asarray(model.nodes, float)
    per = []
    for b in model.blocks:
        if b.kind in KINDS and len(b.conn):
            c = np.asarray(b.conn, int) - 1
            per.append((b.kind, c, element_measures(x, c, b.kind)))
    if not per:
        return {}

    def _worst(sel: list[tuple[str, np.ndarray, np.ndarray, np.ndarray]], low: bool) -> list[list[float]]:
        # sel: (kind, conn, indices past, their values)
        if not sel:
            return []
        vals = np.concatenate([v for _k, _c, _i, v in sel])
        bad = np.nan_to_num(-vals if low else vals, nan=-np.inf, posinf=1e30)
        pick = np.argsort(-bad, kind="stable")[:cap]
        offs = np.cumsum([0] + [len(i) for _k, _c, i, _v in sel])
        out = []
        for j in pick:
            n = int(np.searchsorted(offs, j, side="right") - 1)
            kind, conn, ix, v = sel[n]
            e = int(ix[j - offs[n]])
            cen = x[conn[e, :_CORNER_NODES[kind]]].mean(axis=0)
            val = float(v[j - offs[n]])
            out.append([round(float(cen[0]), 4), round(float(cen[1]), 4), round(float(cen[2]), 4),
                        round(val, 5) if math.isfinite(val) else 1e30])
        return out

    got: dict[str, dict] = {}
    for key, _label, kinds, op, limit, _source in LIMITS:
        fig = _FIGURE.get(key, key)
        sel = []
        for kind, conn, m in per:
            if kind in kinds:
                gone = np.nonzero(_past(m[fig], op, limit))[0]
                if len(gone):
                    sel.append((kind, conn, gone, np.asarray(m[fig], float)[gone]))
        got[ROW_KEYS.get(key, f"solid_{key}")] = {"past": int(sum(len(s[2]) for s in sel)),
                                                 "worst": _worst(sel, op == ">=")}
    sel = []
    for kind, conn, m in per:
        gone = np.zeros(len(conn), bool)
        for k, fig, op, limit, _name in NASTRAN_LIMITS:
            if k == kind:
                gone |= _nastran_past(m[fig], op, limit)
        ix = np.nonzero(gone)[0]
        if len(ix):
            sel.append((kind, conn, ix, np.asarray(m["scaled_jacobian"], float)[ix]))
    got["solid_nastran_past"] = {"past": int(sum(len(s[2]) for s in sel)), "worst": _worst(sel, True)}
    return got


def rows(sq: Mapping | None) -> list[dict]:
    """The verdict rows of a measured model: each LIMITS figure at its worst against its limit, then the elements
    past Nastran's own checks. [] when nothing was measured."""
    sq = sq if isinstance(sq, Mapping) else {}
    figs = sq.get("figures")
    if not isinstance(figs, Mapping) or not figs:
        return []
    out = []
    for key, label, _kinds, op, limit, source in LIMITS:
        f = figs.get(key)
        if not isinstance(f, Mapping) or not isinstance(f.get("worst"), (int, float)):
            continue
        out.append({"key": ROW_KEYS.get(key, f"solid_{key}"), "label": label, "op": op, "limit": limit,
                    "measured": float(f["worst"]), "source": f"engines/solid_shape.py ({source})",
                    "past": int(f.get("past") or 0), "at": list(f.get("at") or []),
                    **({"past_of": int(f["of"])} if isinstance(f.get("of"), int) else {})})
    raw = sq.get("nastran_past")
    past: Mapping = raw if isinstance(raw, Mapping) else {}
    # RESULT-4: the ELEMENTS past any of the checks, each once (an element past two checks was counted twice, so the
    # row said 4 where 3 elements are - and the panel's count, the elements themselves, said 3); a record from before
    # it adds the checks' counts as it did. Past or not is unchanged: any element past any check.
    n = sq.get("nastran_elements")
    out.append({"key": "solid_nastran_past", "label": "Solid elements past Nastran's own GEOMCHECK limits", "op": "==",
                "limit": 0, "measured": int(n) if isinstance(n, int) else int(sum(int(v) for v in past.values())),
                "source": "engines/solid_shape.py (MSC Nastran GEOMCHECK defaults)"})
    return out


def worst_words(sq: Mapping | None) -> str:
    """One plain line for the result: how many elements are past a shape target and where the worst is. "" when
    none is, or nothing was measured."""
    sq = sq if isinstance(sq, Mapping) else {}
    n, total = int(sq.get("past_any") or 0), int(sq.get("elements") or 0)
    if not n or not total:
        return ""
    raw = sq.get("figures")
    figs: Mapping = raw if isinstance(raw, Mapping) else {}
    worst: tuple[float, str, Mapping] | None = None
    for key, label, _kinds, op, limit, _source in LIMITS:
        f = figs.get(key)
        if isinstance(f, Mapping) and int(f.get("past") or 0):
            gap = (limit - float(f["worst"])) / limit if op == ">=" else (float(f["worst"]) - limit) / limit
            if worst is None or gap > worst[0]:
                worst = (gap, label, f)
    line = f"{n:,} of {total:,} solid elements ({100.0 * n / total:.2g}%) are past a shape target."
    if worst is not None and worst[2].get("at"):
        at = ", ".join(f"{float(t):.4g}" for t in worst[2]["at"])
        line += f" The worst is at ({at}) mm."
    return line


__all__ = ["ASKED", "BRICKS", "HEADER_KEY", "KINDS", "LIMITS", "NASTRAN_LIMITS", "REST", "RULE", "asked_values", "element_measures", "faces_of", "measure",
           "places", "rows", "worst_words"]
