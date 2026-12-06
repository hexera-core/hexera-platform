"""LAD-cfd-tmp83: highly skewed faces mended where they are (engines/bodyfit/skew_mend.py)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from meshpipeline.engines.bodyfit import skew_mend as SM


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    # fewer step halvings: the same search, faster
    monkeypatch.setattr(SM, "STEP_END", 1.0 / 32.0)


# #
# wall-layer cells turning round a convex edge, a thicker cell row over them, extruded along the edge
# #

def _extrude(P2: np.ndarray, quads: list, zs: list) -> dict:
    n2 = len(P2)
    P = np.array([[x, y, z] for z in zs for (x, y) in P2], float)
    cells = [[v + lv * n2 for v in q] + [v + (lv + 1) * n2 for v in q] for lv in range(len(zs) - 1) for q in quads]
    loc = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    seen: dict = {}
    for c, h in enumerate(cells):
        cen = P[h].mean(0)
        for lf in loc:
            f = [h[i] for i in lf]
            X = P[f]
            n = np.cross(X[1] - X[0], X[2] - X[0]) + np.cross(X[2] - X[0], X[3] - X[0])
            if np.dot(n, X.mean(0) - cen) < 0:
                f = f[::-1]
            key = tuple(sorted(f))
            if key in seen:
                seen[key][2] = c
            else:
                seen[key] = [f, c, -1]
    inner, bnd = [], []
    for f, o, n in seen.values():
        if n >= 0:
            if o > n:
                o, n, f = n, o, f[::-1]
            inner.append((o, n, f))
        else:
            bnd.append((o, f))
    inner.sort(key=lambda t: (t[0], t[1]))
    bnd.sort(key=lambda t: (t[0], t[1]))
    faces = [f for _o, _n, f in inner] + [f for _o, f in bnd]
    size = np.array([len(f) for f in faces], np.int32)
    return {"points": P, "verts": np.concatenate(faces).astype(np.int32),
            "start": (np.cumsum(size) - size).astype(np.int64), "size": size,
            "owner": np.array([o for o, _n, _f in inner] + [o for o, _f in bnd], np.int32),
            "neighbour": np.array([n for _o, n, _f in inner], np.int32), "n_cells": len(cells)}


def corner(alpha_deg: float, tilt_deg: float = 0.0, *, a: float = 0.5, nt: int = 2, layers: int = 4,
           t: float = 0.02, g: float = 1.2, cap: float = 0.3) -> dict:
    """Layer columns on the two faces of a convex edge whose body angle is alpha_deg, the edge column turned
    tilt_deg off the bisector (as the builder's smoothing leaves it), one thicker row on top, 3 cells along the edge."""
    al, th = np.radians(alpha_deg), np.radians(tilt_deg)
    u1, n1 = np.array([-1.0, 0.0]), np.array([0.0, 1.0])
    u2, n2 = np.array([-np.cos(al), -np.sin(al)]), np.array([np.sin(al), -np.cos(al)])
    H = [0.0] + list(np.cumsum([t * g ** k for k in range(layers)])) + [cap]
    mid = (n1 + n2) / np.linalg.norm(n1 + n2)
    mid = np.array([np.cos(th) * mid[0] - np.sin(th) * mid[1], np.sin(th) * mid[0] + np.cos(th) * mid[1]])
    mid = mid / np.dot(mid, n1)
    pts: list = []
    idx: dict = {}

    def at(key, xy):
        if key not in idx:
            idx[key] = len(pts)
            pts.append(xy)
        return idx[key]

    quads = []
    for side, (u, n) in enumerate(((u1, n1), (u2, n2))):
        for i in range(nt):
            for k in range(len(H) - 1):
                def p(ii, kk, u=u, n=n, side=side):
                    return at(("c", kk), H[kk] * mid) if ii == 0 else at((side, ii, kk), u * a * ii + n * H[kk])
                q = [p(i, k), p(i + 1, k), p(i + 1, k + 1), p(i, k + 1)]
                X = np.array([pts[v] for v in q])
                area = 0.5 * sum(X[j][0] * X[(j + 1) % 4][1] - X[(j + 1) % 4][0] * X[j][1] for j in range(4))
                quads.append(q if area > 0 else q[::-1])
    return _extrude(np.array(pts), quads, [0.0, 0.5, 1.0, 1.5])


def _measure(m: dict) -> dict:
    p = SM.Patch(m, np.arange(m["n_cells"]), np.arange(len(m["size"])), np.zeros((m["n_cells"], 3)))
    r = p.measure(m["points"][p.points])
    return {**r, "skew": r["skew"][np.argsort(p.faces)]}


# #
# the measure is checkMesh's, and the cause
# #

def test_patch_measure_matches_the_whole_mesh_measure():
    from meshpipeline.engines import cfd_cell_measures as CM
    m = corner(62.0)
    r = _measure(m)
    whole = CM._measure(m)
    worst = np.zeros(m["n_cells"])
    np.maximum.at(worst, m["owner"], r["skew"])
    np.maximum.at(worst, m["neighbour"], r["skew"][:len(m["neighbour"])])
    assert np.allclose(worst, whole["skewness"], rtol=1e-9, atol=1e-12)
    assert np.allclose(r["vol"], whole["min_volume"], rtol=1e-9)


def test_layers_round_a_convex_edge_read_skewed_by_the_edge_angle():
    # about 2.5 / tan(angle / 2) on the side face at the edge, whatever the cell sizes
    for alpha, want in ((90.0, 2.5), (62.0, 4.16)):
        assert float(_measure(corner(alpha))["skew"].max()) == pytest.approx(want, abs=0.06)
    assert float(_measure(corner(90.0, 35.0))["skew"].max()) > 3.1


# #
# the mend
# #

def _bad(m, limit):
    return np.where(_measure(m)["skew"] > limit)[0]


def test_a_crooked_edge_column_is_squared_and_the_wall_never_moves():
    m = corner(90.0, 35.0)
    before = _measure(m)
    bad = _bad(m, 3.0)
    assert len(bad) > 0
    X, rec = SM.mend_points(m, bad, limit=3.0, aim=2.7)
    after = _measure({**m, "points": X})
    assert after["ok"] and rec["changed"] and rec["faces_mended"] >= 1
    assert rec["faces_mended"] + rec["faces_left"] == len(bad)
    assert float(after["skew"][bad].max()) < float(before["skew"][bad].max())
    on_b = SM.boundary_points(m)
    assert np.array_equal(X[on_b], m["points"][on_b])
    # no cell squashed past the share kept; no face risen past where it was or past the aim
    assert np.all(after["vol"] >= SM.MIN_VOLUME_SHARE * before["vol"] - 1e-18)
    assert np.all(after["skew"] <= np.maximum(before["skew"], 2.7) + 1e-6)
    assert float(after["non_ortho"].max()) <= float(before["non_ortho"].max()) + 1e-9
    assert float(after["orth"].min()) >= float(before["orth"].min()) - 1e-9


def test_the_mend_is_repeatable():
    m = corner(90.0, 35.0)
    bad = _bad(m, 3.0)
    X1, r1 = SM.mend_points(m, bad, limit=3.0, aim=2.7)
    X2, r2 = SM.mend_points({**m, "points": m["points"].copy()}, bad[::-1], limit=3.0, aim=2.7)
    assert np.array_equal(X1, X2) and r1 == r2


def test_an_edge_too_sharp_to_square_is_left_as_it_was_and_said():
    # past the limit by the edge's angle alone: no move helps, nothing is made worse, and it is said
    m = corner(62.0)
    before = _measure(m)
    bad = _bad(m, SM.SKEW_LIMIT)
    X, rec = SM.mend_points(m, bad)
    after = _measure({**m, "points": X})
    assert after["ok"] and rec["faces_left"] == len(bad) and rec["faces_mended"] == 0
    assert np.all(after["skew"] <= np.maximum(before["skew"], SM.SKEW_AIM) + 1e-6)
    assert SM.words(rec) == ""
    # a spot not squared is left exactly as built: no silent half-mend
    assert np.array_equal(X, m["points"]) and rec["changed"] is False


def test_a_run_of_spots_no_move_can_square_ends_the_pass(monkeypatch):
    m = corner(62.0)
    bad = _bad(m, SM.SKEW_LIMIT)
    assert len(bad) > 2
    calls = []
    real = SM.search
    monkeypatch.setattr(SM, "search", lambda *a, **k: calls.append(1) or real(*a, **k))
    monkeypatch.setattr(SM, "STALL_SPOTS", 2)
    X, rec = SM.mend_points(m, bad)
    # two spots on each ring, then the rest are left as built
    assert len(calls) == 2 * SM.RINGS and rec["stalled"] is True
    assert rec["faces_left"] == len(bad) and np.array_equal(X, m["points"])


def test_the_least_skewed_faces_go_first():
    m = corner(90.0, 35.0)
    topo = SM._Topo(m)
    bad = [int(f) for f in _bad(m, 3.0)]
    from meshpipeline.engines import cfd_cell_measures as CM
    _v, cc = CM.volumes_and_centres(m)
    order = SM._order(m, m["points"], cc, topo, bad[::-1])
    sk = _measure(m)["skew"]
    assert sorted(order) == sorted(bad)
    assert all(sk[a] <= sk[b] + 1e-12 for a, b in zip(order, order[1:]))
    assert np.allclose(SM.face_skew(m, m["points"], cc, topo, np.array(sorted(bad))), sk[sorted(bad)])


def test_nothing_asked_changes_nothing():
    m = corner(90.0)
    X, rec = SM.mend_points(m, [])
    assert np.array_equal(X, m["points"]) and rec["changed"] is False


def test_spots_list_each_face_with_its_inner_points():
    m = corner(90.0, 35.0)
    topo = SM._Topo(m)
    bad = [int(f) for f in _bad(m, 3.0)]
    got = list(SM.spots(topo, bad[::-1], 1))
    assert [f for fs, _ in got for f in fs] == bad[::-1]
    on_b = SM.boundary_points(m)
    assert all(not on_b[mv].any() for _fs, mv in got)
    assert len(list(SM.spots(topo, bad, 2))[0][1]) >= len(got[0][1])


def test_words():
    assert SM.words({}) == "" and SM.words({"changed": False}) == ""
    one = SM.words({"changed": True, "faces_mended": 1, "moved_max_mm": 0.012, "layers_moved": True,
                    "places_mm": [[1.0, 2.5, -3.0]]})
    assert "1 cell face " in one and "was squared up where it was" in one and "1, 2.5, -3 mm" in one
    assert "wall itself did not move" in one and "0.012 mm" in one
    many = SM.words({"changed": True, "faces_mended": 3, "faces_left": 1, "layers_moved": False})
    assert "3 cell faces" in many and "were squared up" in many and "1 more could not" in many


# #
# on a case: checkMesh's set in, the points file out, the copy put back
# #

def _write_case(ws: Path, m: dict, bad: np.ndarray) -> None:
    pm = ws / "constant" / "polyMesh"
    (pm / "sets").mkdir(parents=True)
    hdr = "FoamFile\n{{\n    version 2.0; format ascii; class {c}; object {o};\n}}\n"
    P = m["points"]
    (pm / "points").write_text(hdr.format(c="vectorField", o="points") + f"{len(P)}\n(\n"
                               + "\n".join(f"({x:.17g} {y:.17g} {z:.17g})" for x, y, z in P) + "\n)\n")
    rows = [m["verts"][s:s + n] for s, n in zip(m["start"], m["size"])]
    (pm / "faces").write_text(hdr.format(c="faceList", o="faces") + f"{len(rows)}\n(\n"
                              + "\n".join(f"{len(r)}({' '.join(map(str, r))})" for r in rows) + "\n)\n")
    for name, arr in (("owner", m["owner"]), ("neighbour", m["neighbour"])):
        (pm / name).write_text(hdr.format(c="labelList", o=name) + f"{len(arr)}\n(\n"
                               + "\n".join(map(str, arr)) + "\n)\n")
    (pm / "sets" / "skewFaces").write_text(hdr.format(c="faceSet", o="skewFaces") + f"{len(bad)}\n(\n"
                                           + "\n".join(map(str, bad)) + "\n)\n")


def test_mend_on_a_case_reads_the_set_writes_points_and_restores(tmp_path):
    from meshpipeline.engines import cfd_cell_measures as CM
    m = corner(90.0, 35.0)
    bad = _bad(m, 3.0)
    _write_case(tmp_path, m, bad)
    orig = (tmp_path / "constant" / "polyMesh" / "points").read_text()
    rec = SM.mend(tmp_path, limit=3.0, aim=2.7)
    assert rec["faces_asked"] == len(bad) and rec["faces_mended"] >= 1 and rec["changed"]
    m2 = CM.read(tmp_path)
    assert float(_measure(m2)["skew"][bad].max()) < float(_measure(m)["skew"][bad].max())
    assert (tmp_path / SM.BACKUP).exists()
    assert SM.restore(tmp_path)
    assert (tmp_path / "constant" / "polyMesh" / "points").read_text() == orig
    SM.drop_backup(tmp_path)
    assert not (tmp_path / SM.BACKUP).exists()


def test_mend_off_or_no_set_does_nothing(tmp_path, monkeypatch):
    assert SM.mend(tmp_path) == {}
    monkeypatch.setattr(SM, "ENABLED", [False])
    assert SM.mend(tmp_path, faces=[1, 2]) == {}


# #
# the runner's check: mend, check again, keep or put back
# #

def _runner_case(tmp_path, monkeypatch):
    # the runner mends past checkMesh's own line; here the line is lowered so the crooked edge is past it
    monkeypatch.setattr(SM, "mend", lambda ws, faces=None, _m=SM.mend: _m(ws, faces, limit=3.0, aim=2.7))
    m = corner(90.0, 35.0)
    bad = _bad(m, 3.0)
    _write_case(tmp_path, m, bad)
    return bad


def test_runner_check_mends_and_checks_again(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import runner as R
    bad = _runner_case(tmp_path, monkeypatch)
    seen = iter([{"mesh_ok": False, "failed_checks": 1, "skew_faces": len(bad), "max_skewness": 3.2, "fatal": []},
                 {"mesh_ok": True, "failed_checks": 0, "skew_faces": 0, "max_skewness": 2.9, "fatal": []}])
    monkeypatch.setattr(R, "_check", lambda ws, bashrc: next(seen))
    q, rec = R._check_mended(tmp_path, bashrc="x")
    assert q["mesh_ok"] and rec["skew_faces_before"] == len(bad) and rec["skew_faces_after"] == 0
    assert not (tmp_path / SM.BACKUP).exists()
    assert "squared up" in R._skew_words([rec])


def test_runner_check_puts_the_points_back_when_the_check_gets_worse(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import runner as R
    bad = _runner_case(tmp_path, monkeypatch)
    orig = (tmp_path / "constant" / "polyMesh" / "points").read_text()
    seen = iter([{"mesh_ok": False, "failed_checks": 1, "skew_faces": len(bad), "fatal": []},
                 {"mesh_ok": False, "failed_checks": 1, "skew_faces": 0, "fatal": ["negative volume"]},
                 {"mesh_ok": False, "failed_checks": 1, "skew_faces": len(bad), "fatal": []}])
    monkeypatch.setattr(R, "_check", lambda ws, bashrc: next(seen))
    q, rec = R._check_mended(tmp_path, bashrc="x")
    assert rec["undone"] and not rec["changed"]
    assert (tmp_path / "constant" / "polyMesh" / "points").read_text() == orig
    assert q["skew_faces"] == len(bad) and R._skew_words([rec]) == ""


def test_runner_check_leaves_a_broken_or_clean_mesh_alone(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import runner as R
    monkeypatch.setattr(R, "_check", lambda ws, bashrc: {"fatal": ["negative volume"], "skew_faces": 3})
    assert R._check_mended(tmp_path, bashrc="x")[1] == {}
    monkeypatch.setattr(R, "_check", lambda ws, bashrc: {"fatal": [], "skew_faces": 0, "mesh_ok": True})
    assert R._check_mended(tmp_path, bashrc="x")[1] == {}


def test_gate_runs_the_mend_only_on_few_faces_just_past_the_line():
    assert SM.gate(4, 4.2) == "" and SM.gate(SM.GATE_FACES, SM.GATE_WORST) == "" and SM.gate(3, None) == ""
    assert "more than" in SM.gate(SM.GATE_FACES + 1, 4.1)
    assert "worst skewness" in SM.gate(3, 4.95)


def test_runner_check_skips_a_mesh_far_past_the_line_and_says_nothing(tmp_path, monkeypatch):
    from meshpipeline.engines.bodyfit import runner as R
    bad = _runner_case(tmp_path, monkeypatch)
    orig = (tmp_path / "constant" / "polyMesh" / "points").read_text()
    calls = []

    def check(ws, bashrc):
        calls.append(1)
        return {"mesh_ok": False, "failed_checks": 1, "skew_faces": len(bad), "max_skewness": 6.25, "fatal": []}
    monkeypatch.setattr(R, "_check", check)
    monkeypatch.setattr(SM, "mend", lambda *a, **k: (_ for _ in ()).throw(AssertionError("mend ran")))
    q, rec = R._check_mended(tmp_path, bashrc="x")
    assert len(calls) == 1 and rec["skipped"] and rec["changed"] is False
    assert (tmp_path / "constant" / "polyMesh" / "points").read_text() == orig
    assert R._skew_words([rec]) == ""
