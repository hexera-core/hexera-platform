# Responsibility: Measure an FEA solid mesh's element quality the way the target solvers judge it - the Jacobian over the whole curved element, the scaled Jacobian, the Jacobian ratio, the aspect ratio and the dihedral angles - and hold each to the strictest limit among the version-1 solvers.
# Boundaries: engine-neutral and pure numpy over the internal mesh (engines/gmsh/abaqus_deck.SolidMesh: nodes, 4- or 10-node tetrahedra in solver order). It decides no verdict: the gate (VER-1) and the production limits (VER-2) read these numbers (engines/gmsh/gates.py, engines/verdict_limits.py).
# Collaborates with: engines/gmsh/fea_adapter.py (measures every FEA mesh into quality.json), engines/fea_results.py (says the numbers in words), docs/RULES.md (VER-2 rows for FEA meshes).
"""FEA ELEMENT QUALITY, MEASURED.

Per element (corner nodes 1-4, then the edge midpoints 1-2, 2-3, 3-1, 1-4, 2-4, 3-4: the Abaqus
and CalculiX order the deck writes):

* JACOBIAN: the determinant of the map from the reference tetrahedron, sampled at the 10 nodes and
  the centroid - the whole curved element, not only its corners (Johnen et al., CAD 103, 2018).
  Not above zero anywhere means the element is inverted: no solver assembles it (VER-1).
* SCALED JACOBIAN: Verdict's scaled Jacobian of the element's straight corner shape (1 for a perfect
  tetrahedron), for 4-node and 10-node elements alike (#1130, 16 Dec). The curving is judged by the
  Jacobian above: a valid curved element reads its corner shape here, an invalid one reads below 0.
* JACOBIAN RATIO: the largest Jacobian over the smallest across the nodes (Ansys's corner-node
  form; 1 for a straight element).
* ASPECT RATIO: the longest edge over the shortest height (corner to opposite face), divided by
  that ratio for a perfect tetrahedron, so a perfect one reads 1.
* DIHEDRAL ANGLES: the angles between each pair of faces (70.5 degrees for a perfect one).

THE LIMITS (Hexera's internal gate: the strictest of the version-1 solvers, design section 9;
sources in Documents/HEXERA_FEA_RESEARCH.md section 3). Every one is a NOTE: only an inverted
element (a Jacobian not above zero) fails a mesh.
  scaled Jacobian at least 0.1 for 4-node and 10-node tetrahedra alike (contracts/quality_limits.
  FEA_SCALED_JACOBIAN_LIMIT, #1130: Verdict's 0.2 flagged 16 of 17 of our meshes, 0.1 the real slivers);
  Jacobian ratio at most 30 (Ansys MAPDL's corner-node warning);
  aspect ratio at most 20 (Ansys MAPDL's warning; Abaqus warns on its own measure at 10);
  dihedral angles between 5 and 170 degrees.
"""
from __future__ import annotations

import math

import numpy as np

from meshpipeline.contracts.quality_limits import FEA_SCALED_JACOBIAN_LIMIT

#: (key, label, op, limit, source) - the FEA rows of the production limits (VER-2)
LIMITS: tuple[tuple[str, str, str, float, str], ...] = (
    ("fea_min_scaled_jacobian", "Worst scaled Jacobian (1 is a perfect element)", ">=", FEA_SCALED_JACOBIAN_LIMIT,
     "Hexera's shape limit for 4- and 10-node tetrahedra, the corner shape (contracts/quality_limits, #1130)"),
    ("fea_max_jacobian_ratio", "Worst Jacobian ratio across an element's nodes", "<=", 30.0,
     "Ansys MAPDL shape check, corner-node Jacobian ratio warning"),
    # dev 14 Dec: beside a typed "aspect ratio under 2.7" (longest edge over shortest, engines/fea_requirements) the
    # report read 4.41 here and 3.008 there - each says which aspect ratio it is
    ("fea_max_aspect_ratio", "Worst aspect ratio, Ansys's measure (1 is a perfect element)", "<=", 20.0,
     "Ansys MAPDL shape check, aspect ratio warning"),
    ("fea_min_dihedral_deg", "Smallest angle between two faces of an element (degrees)", ">=", 5.0,
     "Hexera's internal gate: the dihedral range 5 to 170 degrees"),
    ("fea_max_dihedral_deg", "Largest angle between two faces of an element (degrees)", "<=", 170.0,
     "Hexera's internal gate: the dihedral range 5 to 170 degrees"),
)

#: THE OLD SICN NOTE FLOOR FOR CURVED (QUADRATIC) TETRAHEDRA (22 Oct): still read by the gmsh FEA route's
#: minSICN counts (engines/gmsh/fea_adapter.py, engines/fea_engineer.py, engines/fea_local_rework.py) until they
#: count the corner scaled Jacobian against contracts/quality_limits.FEA_SCALED_JACOBIAN_LIMIT (#1130). The
#: scaled Jacobian row no longer reads it: it is the corner shape for both orders now.
QUADRATIC_SCALED_JACOBIAN = 0.01


def limits_for(order: int) -> tuple[tuple[str, str, str, float, str], ...]:
    """LIMITS for elements of this order: one set for 4-node and 10-node tetrahedra (#1130: the scaled
    Jacobian is the corner shape for both, held to FEA_SCALED_JACOBIAN_LIMIT)."""
    del order
    return LIMITS


#: the reference tetrahedron's points the Jacobian is sampled at: the 4 corners, the 6 edge
#: midpoints (in the deck's order) and the centroid, as (xi, eta, zeta)
_CORNERS = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=float)
_EDGES = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
_SAMPLES = np.vstack([_CORNERS, [(_CORNERS[a] + _CORNERS[b]) / 2 for a, b in _EDGES], [[0.25, 0.25, 0.25]]])
#: a perfect tetrahedron's longest edge over its shortest height: 1 / sqrt(2/3)
_PERFECT_ASPECT = 1.0 / math.sqrt(2.0 / 3.0)
_CHUNK = 50_000
#: the solver readings measure() also keeps the worst of: (key, smallest is worst)
_EXTRA = (("min_face_angle", True), ("max_face_angle", False), ("edge_ratio", False), ("aspect_raw", False),
          ("midside_offset", False), ("midside_bend", False))


def _dN10(p: np.ndarray) -> np.ndarray:
    """The 10-node tetrahedron's shape-function gradients (10, 3) at reference point p."""
    xi, eta, zeta = p
    L = np.array([1 - xi - eta - zeta, xi, eta, zeta])
    dL = np.array([[-1, -1, -1], [1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=float)
    d = np.zeros((10, 3))
    for i in range(4):
        d[i] = (4 * L[i] - 1) * dL[i]
    for k, (a, b) in enumerate(_EDGES):
        d[4 + k] = 4 * (L[a] * dL[b] + L[b] * dL[a])
    return d


_DN = np.stack([_dN10(p) for p in _SAMPLES])          # (11, 10, 3)


def _det3(m: np.ndarray) -> np.ndarray:
    return (m[..., 0, 0] * (m[..., 1, 1] * m[..., 2, 2] - m[..., 1, 2] * m[..., 2, 1])
            - m[..., 0, 1] * (m[..., 1, 0] * m[..., 2, 2] - m[..., 1, 2] * m[..., 2, 0])
            + m[..., 0, 2] * (m[..., 1, 0] * m[..., 2, 1] - m[..., 1, 1] * m[..., 2, 0]))


def element_measures(X: np.ndarray) -> dict[str, np.ndarray]:
    """Per element, for coordinates X (E, 4|10, 3): min_detj, jac_ratio, scaled_jacobian,
    aspect, min_dihedral, max_dihedral (degrees)."""
    P = X[:, :4, :]
    e01, e02, e03 = P[:, 1] - P[:, 0], P[:, 2] - P[:, 0], P[:, 3] - P[:, 0]
    det_lin = np.einsum("ij,ij->i", e03, np.cross(e01, e02))    # 6 x volume
    if X.shape[1] == 10:
        J = np.einsum("eak,saj->sekj", X, _DN)                 # (11, E, 3, 3)
        dets = _det3(J)                                        # (11, E)
        min_detj = dets.min(axis=0)
        node = dets[:10]
        with np.errstate(divide="ignore", invalid="ignore"):
            ratio = np.where(node.min(axis=0) > 0, node.max(axis=0) / node.min(axis=0), np.inf)
    else:
        min_detj = det_lin
        ratio = np.where(det_lin > 0, 1.0, np.inf)
    # Verdict's scaled Jacobian of the straight element
    L0, L1, L2 = P[:, 1] - P[:, 0], P[:, 2] - P[:, 1], P[:, 0] - P[:, 2]
    L3, L4, L5 = P[:, 3] - P[:, 0], P[:, 3] - P[:, 1], P[:, 3] - P[:, 2]
    n = [np.linalg.norm(v, axis=1) for v in (L0, L1, L2, L3, L4, L5)]
    jacobi = np.einsum("ij,ij->i", L3, np.cross(L2, L0))
    lmax = np.max(np.stack([n[0] * n[2] * n[3], n[0] * n[1] * n[4], n[1] * n[2] * n[5], n[3] * n[4] * n[5]]), axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        sj_lin = np.where(lmax > 0, jacobi * math.sqrt(2.0) / lmax, 0.0)
    # THE CORNER SHAPE FOR BOTH ORDERS (#1130): a valid element reads its straight corner shape; an invalid one
    # (a Jacobian not above zero anywhere over the curved element) reads below zero, so no limit can pass it
    sj = np.where(min_detj > 0, sj_lin, np.minimum(sj_lin, 0.0) - (min_detj <= 0))
    # the older figure, the corner shape times the curving's Jacobian loss: kept only for the region tools' own
    # "never make the mesh's worst element worse" check, which is not a limit and is unchanged by #1130
    with np.errstate(divide="ignore", invalid="ignore"):
        curving = np.where(det_lin > 0, np.minimum(min_detj / det_lin, 1.0), 0.0)
    sj_curved = np.where(min_detj > 0, sj_lin * curving, np.minimum(sj_lin, 0.0) - (min_detj <= 0))
    # aspect: longest edge over shortest height (6V = |det|; height to face = 3V / face area)
    longest = np.max(np.stack(n), axis=0)
    faces = ((1, 2, 3), (0, 2, 3), (0, 1, 3), (0, 1, 2))
    areas = np.stack([0.5 * np.linalg.norm(np.cross(P[:, b] - P[:, a], P[:, c] - P[:, a]), axis=1) for a, b, c in faces])
    vol = np.abs(det_lin) / 6.0
    with np.errstate(divide="ignore", invalid="ignore"):
        hmin = np.min(3.0 * vol / np.maximum(areas, 1e-300), axis=0)
        aspect = np.where(hmin > 0, longest / hmin / _PERFECT_ASPECT, np.inf)
    # dihedral angles: between the outward normals of each pair of faces, pi minus their angle
    normals = []
    for k, (a, b, c) in enumerate(faces):
        nrm = np.cross(P[:, b] - P[:, a], P[:, c] - P[:, a])
        opp = P[:, k] - P[:, a]
        s = np.where(np.einsum("ij,ij->i", nrm, opp) > 0, -1.0, 1.0)      # point away from the 4th corner
        nrm = nrm * s[:, None]
        normals.append(nrm / np.maximum(np.linalg.norm(nrm, axis=1), 1e-300)[:, None])
    angs = []
    for i in range(4):
        for j in range(i + 1, 4):
            c = np.clip(np.einsum("ij,ij->i", normals[i], normals[j]), -1.0, 1.0)
            angs.append(180.0 - np.degrees(np.arccos(c)))
    A = np.stack(angs)
    # THE SOLVERS' OWN READINGS (engines/fea_solvers.py): the corner angles of each face triangle,
    # the longest edge over the shortest, and where each midside node sits on its edge
    fang = []
    for a, b, c in faces:
        for p0, p1, p2 in ((a, b, c), (b, c, a), (c, a, b)):
            u, v = P[:, p1] - P[:, p0], P[:, p2] - P[:, p0]
            cosv = np.einsum("ij,ij->i", u, v) / np.maximum(np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1), 1e-300)
            fang.append(np.degrees(np.arccos(np.clip(cosv, -1.0, 1.0))))
    F = np.stack(fang)
    edges = np.stack(n)
    out = {"min_detj": min_detj, "jac_ratio": ratio, "scaled_jacobian": sj, "scaled_jacobian_curved": sj_curved,
           "aspect": aspect,
           "min_dihedral": A.min(axis=0), "max_dihedral": A.max(axis=0),
           "min_face_angle": F.min(axis=0), "max_face_angle": F.max(axis=0),
           "edge_ratio": edges.max(axis=0) / np.maximum(edges.min(axis=0), 1e-300),
           "aspect_raw": aspect * _PERFECT_ASPECT}
    if X.shape[1] == 10:
        offs, bends = [], []
        for k, (a, b) in enumerate(_EDGES):
            pa, pb, pm = X[:, a], X[:, b], X[:, 4 + k]
            L = np.maximum(np.linalg.norm(pb - pa, axis=1), 1e-300)
            t = np.einsum("ij,ij->i", pm - pa, pb - pa) / L ** 2
            offs.append(np.abs(t - 0.5))
            u, v = pm - pa, pb - pm
            cosv = np.einsum("ij,ij->i", u, v) / np.maximum(np.linalg.norm(u, axis=1) * np.linalg.norm(v, axis=1), 1e-300)
            bends.append(np.degrees(np.arccos(np.clip(cosv, -1.0, 1.0))))
        out["midside_offset"] = np.stack(offs).max(axis=0)
        out["midside_bend"] = np.stack(bends).max(axis=0)
    return out


def measure(mesh, set_aside=None) -> dict:
    """The mesh's worst figures and how many elements miss each limit. `mesh`: SolidMesh.
    `set_aside`: gmsh element tags set aside at a cusp (PLAN-fea-10) - left out of the figures and
    the limits, reported on their own; an inverted element is counted wherever it is."""
    if getattr(mesh, "element_nodes", None) is not None:
        return _measure_mixed(mesh, set_aside)
    ids = np.asarray(mesh.node_ids)
    index = np.full(int(ids.max()) + 1, -1, dtype=np.int64)
    index[ids] = np.arange(len(ids))
    xyz = np.asarray(mesh.xyz, dtype=float)
    els = index[np.asarray(mesh.elements)]
    aside_report: dict | None = None
    tags = getattr(mesh, "element_tags", None)
    if set_aside and tags is not None and len(tags) == len(els):
        mask = np.isin(np.asarray(tags), np.asarray(list(set_aside), dtype=np.int64))
        if mask.any():
            m_aside = element_measures(xyz[els[mask]])
            aside_report = {"elements": int(mask.sum()),
                            "inverted": int(np.count_nonzero(m_aside["min_detj"] <= 0)),
                            "min_scaled_jacobian": float(np.min(m_aside["scaled_jacobian"])),
                            "min_dihedral_deg": float(np.min(m_aside["min_dihedral"]))}
            els = els[~mask]
    worst = {"min_detj": math.inf, "scaled_jacobian": math.inf, "jac_ratio": 0.0, "aspect": 0.0,
             "min_dihedral": 180.0, "max_dihedral": 0.0,
             **{k: (math.inf if lo else 0.0) for k, lo in _EXTRA}}
    limits = limits_for(2 if els.shape[1] == 10 else 1)
    sj_limit = next(lim for k, _lab, _op, lim, _src in limits if k == "fea_min_scaled_jacobian")
    inverted = 0
    over = {k: 0 for k, *_ in LIMITS}
    where = {}
    for s in range(0, len(els), _CHUNK):
        X = xyz[els[s:s + _CHUNK]]
        m = element_measures(X)
        inverted += int(np.count_nonzero(m["min_detj"] <= 0))
        cen = X[:, :4].mean(axis=1)
        for key, arr, low in (("scaled_jacobian", m["scaled_jacobian"], True), ("jac_ratio", m["jac_ratio"], False),
                              ("aspect", m["aspect"], False), ("min_dihedral", m["min_dihedral"], True),
                              ("max_dihedral", m["max_dihedral"], False), ("min_detj", m["min_detj"], True),
                              *((k, m[k], lo) for k, lo in _EXTRA if k in m)):
            i = int(np.argmin(arr) if low else np.argmax(arr))
            v = float(arr[i])
            if (low and v < worst[key]) or (not low and v > worst[key]):
                worst[key] = v
                where[key] = [round(float(c), 6) for c in cen[i]]
        over["fea_min_scaled_jacobian"] += int(np.count_nonzero(m["scaled_jacobian"] < sj_limit))
        over["fea_max_jacobian_ratio"] += int(np.count_nonzero(m["jac_ratio"] > 30.0))
        over["fea_max_aspect_ratio"] += int(np.count_nonzero(m["aspect"] > 20.0))
        over["fea_min_dihedral_deg"] += int(np.count_nonzero(m["min_dihedral"] < 5.0))
        over["fea_max_dihedral_deg"] += int(np.count_nonzero(m["max_dihedral"] > 170.0))

    def r(v: float) -> float | None:
        # FULL PRECISION: the verdict reads these, and 0.19999 rounded to 0.2 would pass a limit it
        # misses. Only the words round (engines/verdict_limits.words, engines/fea_results.py).
        return None if not math.isfinite(v) else float(v)

    figures = {"fea_min_scaled_jacobian": r(worst["scaled_jacobian"]),
               "fea_max_jacobian_ratio": r(worst["jac_ratio"]),
               "fea_max_aspect_ratio": r(worst["aspect"]),
               "fea_min_dihedral_deg": r(worst["min_dihedral"]),
               "fea_max_dihedral_deg": r(worst["max_dihedral"])}
    # the solvers' own readings (engines/fea_solvers.py), not production limits of their own
    readings = {"fea_min_face_angle_deg": r(worst["min_face_angle"]),
                "fea_max_face_angle_deg": r(worst["max_face_angle"]),
                "fea_max_edge_ratio": r(worst["edge_ratio"]),
                "fea_max_aspect_raw": r(worst["aspect_raw"]),
                **({"fea_max_midside_offset": r(worst["midside_offset"]),
                    "fea_max_midside_bend_deg": r(worst["midside_bend"])} if els.shape[1] == 10 else {})}
    if aside_report is not None:
        inverted += int(aside_report["inverted"])
    return {**figures, **readings, "fea_inverted": inverted, "elements": int(len(els)),
            **({"set_aside": aside_report} if aside_report is not None else {}),
            "over_limit": over, "worst_at_m": where,
            "limits": [{"key": k, "label": lab, "op": op, "limit": lim, "source": src,
                        "measured": figures[k], "elements_over": over[k]} for k, lab, op, lim, src in limits]}


def _measure_mixed(mesh, set_aside=None) -> dict:
    """measure() for a mesh holding hexahedra, prisms or pyramids (abaqus_deck.SolidMesh.element_nodes): the
    tetrahedra measured exactly as measure() does; every other element by its corner Jacobians
    (engines/solid_shape.element_measures, Verdict's scaled Jacobian per kind; zero or less is inverted). The worst
    scaled Jacobian and the inverted count cover every element; the other figures are the tetrahedra's."""
    from meshpipeline.engines import solid_shape as ss
    from meshpipeline.engines.gmsh.abaqus_deck import KINDS, SolidMesh, kind_counts

    en = np.asarray(mesh.element_nodes, dtype=np.int64)
    el = np.asarray(mesh.elements, dtype=np.int64)
    tw = 10 if np.isin(en, [10, 13, 15, 20]).any() else 4
    tet = en == tw
    tags = np.asarray(getattr(mesh, "element_tags", np.zeros(0)), dtype=np.int64)
    sub = SolidMesh(mesh.node_ids, mesh.xyz, el[tet][:, :tw], np.asarray(mesh.element_volume)[tet], {},
                    element_tags=tags[tet] if len(tags) == len(el) else np.zeros(0, dtype=np.int64))
    out = measure(sub, set_aside)
    ids = np.asarray(mesh.node_ids, dtype=np.int64)
    index = np.full(int(ids.max()) + 1, -1, dtype=np.int64)
    index[ids] = np.arange(len(ids))
    xyz = np.asarray(mesh.xyz, dtype=float)
    card = {"hex": "CHEXA", "wedge": "CPENTA", "pyr": "CPYRAM"}
    row = next(r for r in out["limits"] if r["key"] == "fea_min_scaled_jacobian")
    worst, inverted, over, at = math.inf, 0, 0, None
    for n, kind in KINDS.items():
        pick = en == n
        if kind.family == "tet" or not pick.any():
            continue
        rows = index[el[pick][:, :kind.corners]]
        sj = ss.element_measures(xyz, rows, card[kind.family])["scaled_jacobian"]
        inverted += int(np.count_nonzero(sj <= 0))
        over += int(np.count_nonzero(sj < row["limit"]))
        i = int(np.argmin(sj))
        if float(sj[i]) < worst:
            worst, at = float(sj[i]), xyz[rows[i]].mean(axis=0)
    tet_sj = out.get("fea_min_scaled_jacobian")
    if math.isfinite(worst) and (tet_sj is None or worst < tet_sj):
        out["fea_min_scaled_jacobian"] = worst
        out["worst_at_m"]["scaled_jacobian"] = [round(float(c), 6) for c in at]
    out["fea_inverted"] = int(out["fea_inverted"]) + inverted
    out["over_limit"]["fea_min_scaled_jacobian"] += over
    row["measured"] = out["fea_min_scaled_jacobian"]
    row["elements_over"] = out["over_limit"]["fea_min_scaled_jacobian"]
    out["elements"] = int(len(el))
    out["kinds"] = kind_counts(en)
    out["non_tet"] = {"elements": int(np.count_nonzero(~tet)), "inverted": inverted,
                      "min_scaled_jacobian": worst if math.isfinite(worst) else None,
                      "measure": "corner Jacobians (Verdict scaled Jacobian per kind); the other figures are the "
                                 "tetrahedra's"}
    return out


__all__ = ["LIMITS", "QUADRATIC_SCALED_JACOBIAN", "element_measures", "limits_for", "measure"]
