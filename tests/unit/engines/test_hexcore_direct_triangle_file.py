"""LAD-cfd-tmp15: a triangle file that is already one clean closed surface is re-meshed from its own triangles, not
wrapped; a file that is not clean (open, shared edges, pinched points, crossing, one inside another) still goes to the
wrap, and the told line says what was found either way."""
from __future__ import annotations

import json

import numpy as np
import pytest

from meshpipeline.cad.alpha_wrap import direct as DI
from meshpipeline.cad.alpha_wrap.mesh_ops import volumes, weld

_CUBE_F = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4],
                    [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]], np.int64)


def _box(lo, size) -> tuple[np.ndarray, np.ndarray]:
    lo, s = np.asarray(lo, float), np.asarray(size, float) * np.ones(3)
    c = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]], float)
    return lo + c * s, _CUBE_F.copy()


def _join(*parts) -> tuple[np.ndarray, np.ndarray]:
    T = np.vstack([V[F] for V, F in parts])
    return weld(T, tol=1e-9)


def test_a_clean_closed_box_is_read_clean_and_turned_outward():
    V, F = _box([0, 0, 0], 10)
    F = F[:, ::-1].copy()                           # wound inward as drawn
    F[3] = F[3][::-1]                               # ...and one face against its neighbours
    Fo, rec = DI.read_closed(V, F)
    assert Fo is not None and rec["clean"] and rec["pieces"] == 1
    assert volumes(V, Fo)[0] == pytest.approx(1000.0)
    assert DI.words({**rec, "used": True}).startswith("Your triangle file is one clean closed surface")


def test_two_separate_clean_boxes_are_clean_too():
    Fo, rec = DI.read_closed(*_join(_box([0, 0, 0], 10), _box([20, 0, 0], 5)))
    assert Fo is not None and rec["pieces"] == 2
    assert "2 clean closed surfaces" in DI.words({**rec, "used": True})


@pytest.mark.parametrize("case, found", [
    ("open", "open edges"),
    ("shared", "edges shared by more than two triangles"),
    ("pinched", "points where pieces of it touch at a single point"),
    ("crossing", "of its triangles cross others"),
    ("nested", "pieces of it lie inside another"),
])
def test_a_file_that_is_not_clean_goes_to_the_wrap_and_says_what_was_found(case, found):
    if case == "open":
        V, F = _box([0, 0, 0], 10)
        F = F[1:]
    elif case == "shared":
        # two boxes sharing one whole edge: four triangles on it
        V, F = _join(_box([0, 0, 0], 10), _box([10, 10, 0], 10))
    elif case == "pinched":
        V, F = _join(_box([0, 0, 0], 10), _box([10, 10, 10], 10))
    elif case == "crossing":
        V, F = _join(_box([0, 0, 0], 10), _box([5, 4, 3], 10))
    else:
        V, F = _join(_box([0, 0, 0], 10), _box([3, 3, 3], 2))
    Fo, rec = DI.read_closed(V, F)
    assert Fo is None and found in rec["why"]
    said = DI.words(rec)
    assert said.startswith("Your triangle file is not one clean closed surface") and "wrapped" in said


def _fake_remesh(calls):
    def remesh(Vr, Fr, workdir, *, hmax, patch=None, ridge_deg=None, **_kw):
        calls.append({"ridge_deg": ridge_deg, "triangles": int(len(Fr))})
        r = {"hausdorff_mm": [hmax / 20.0], "triangles": int(len(Fr)), "ridge_deg": ridge_deg}
        if patch is not None:
            r["patch_labels"] = np.asarray(patch)
        return np.asarray(Vr, float), np.asarray(Fr, np.int64), r
    return remesh


def _stl(tmp_path, V, F):
    from meshpipeline.cad.alpha_wrap.mesh_ops import write_stl
    write_stl(tmp_path / "input.stl", np.asarray(V) / 1000.0, F)
    return tmp_path / "input.stl"


def test_the_stage_remeshes_a_clean_triangle_file_with_no_caps_wrap_or_projection(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import caps as C
    from meshpipeline.cad.alpha_wrap import project as PJ
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap import stage as ST
    from meshpipeline.cad.alpha_wrap import wrap as WR
    from meshpipeline.cad.alpha_wrap.mesh_ops import open_and_shared, read_wall

    def never(*_a, **_k):
        raise AssertionError("a clean triangle file is not capped, wrapped or projected")
    calls: list = []
    monkeypatch.setattr(C, "cap_and_bridge", never)
    monkeypatch.setattr(WR, "wrap_outside", never)
    monkeypatch.setattr(PJ, "project_back", never)
    monkeypatch.setattr(RM, "remesh", _fake_remesh(calls))
    V, F = _box([0, 0, 0], 40)
    out = ST.run_wrap_wall(_stl(tmp_path, V, F[:, ::-1]), tmp_path / "wrap", hmax_mm=8.0, hmin_mm=0.5,
                           timeout_s=600, reason="stl", direct=True, log=lambda _s: None)
    assert out["direct"]["used"] and "caps" not in out and "wrap" not in out and "sealed_gap_mm" not in out
    assert calls == [{"ridge_deg": DI.RIDGE_DEG, "triangles": 12}]
    W, WF = read_wall(tmp_path / "wrap" / ST.WALL_FILE)
    assert open_and_shared(WF) == (0, 0) and volumes(W, WF)[0] == pytest.approx(64000.0, rel=1e-5)
    assert out["distances"]["wall_to_file_max_mm"] == pytest.approx(0.0, abs=1e-3)
    json.dumps(out, default=float)


def test_the_stage_wraps_a_file_that_is_not_clean_and_says_so(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap import stage as ST
    from meshpipeline.cad.alpha_wrap import wrap as WR
    V, F = _box([0, 0, 0], 40)
    wrapped: list = []

    def fake_wrap(soup, workdir, diag, *, timeout, exe=None, first_max_s=0.0, **_k):
        alpha, offset = WR.sizes(diag)
        wrapped.append(alpha)
        Vw, Fw = _box([-offset] * 3, 40 + 2 * offset)
        return WR.Wrapped(Vw, Fw, alpha, offset, {"rule": WR.RULE})
    calls: list = []
    monkeypatch.setattr(WR, "wrap_outside", fake_wrap)
    monkeypatch.setattr(RM, "remesh", _fake_remesh(calls))
    out = ST.run_wrap_wall(_stl(tmp_path, V, F[1:]), tmp_path / "wrap", hmax_mm=8.0, hmin_mm=0.5, timeout_s=600,
                           reason="stl", direct=True, log=lambda _s: None)
    assert wrapped and not out["direct"].get("used") and out["direct"]["open_edges"] == 3
    assert out["direct"]["words"].startswith("Your triangle file is not one clean closed surface (3 open edges)")
    assert calls[0]["ridge_deg"] is None and out["sealed_gap_mm"] > 0


def test_a_clean_file_whose_own_remesh_fails_is_wrapped_and_says_why(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import remesh as RM
    from meshpipeline.cad.alpha_wrap import stage as ST
    from meshpipeline.cad.alpha_wrap import wrap as WR
    from meshpipeline.engines.bodyfit import wrapped_run as WRP
    V, F = _box([0, 0, 0], 40)

    def fake_wrap(soup, workdir, diag, *, timeout, exe=None, first_max_s=0.0, **_k):
        alpha, offset = WR.sizes(diag)
        Vw, Fw = _box([-offset] * 3, 40 + 2 * offset)
        return WR.Wrapped(Vw, Fw, alpha, offset, {"rule": WR.RULE})
    ok = _fake_remesh([])

    def remesh(Vr, Fr, workdir, **kw):
        if kw.get("ridge_deg") is not None:
            raise RuntimeError("the surface mesher stopped")
        return ok(Vr, Fr, workdir, **kw)
    monkeypatch.setattr(WR, "wrap_outside", fake_wrap)
    monkeypatch.setattr(RM, "remesh", remesh)
    out = ST.run_wrap_wall(_stl(tmp_path, V, F), tmp_path / "wrap", hmax_mm=8.0, hmin_mm=0.5, timeout_s=600,
                           reason="stl", direct=True, log=lambda _s: None)
    di = out["direct"]
    assert di["clean"] and not di.get("used") and di["fell_back"] and "refused" not in out and out["wrap"]
    q = WRP.delivered({"wrap": out})
    assert q["wrapped"] and "did not finish" in q["words"]
    assert "its own triangles could not be re-meshed into a clean wall" in q["words"]
    assert "whose surface is not one closed skin" not in q["words"]


def test_a_directly_remeshed_wall_is_never_called_wrapped():
    from meshpipeline.engines.bodyfit import wrapped_run as WRP
    w = {"reason": "stl", "alpha_mm": 0.07, "wall_pieces": 1, "wall_triangles": 1200,
         "direct": {"rule": DI.RULE, "clean": True, "used": True, "pieces": 1},
         "distances": {"wall_to_file_p95_mm": 0.01, "wall_to_file_max_mm": 0.04}}
    q = WRP.delivered({"wrap": w})
    assert q["direct"] and not q["wrapped"] and q["sealed_gap_mm"] is None
    assert "re-meshed from its own triangles (no wrap)" in q["words"]
    for word in ("wrapped surface", "sealed", "repair the CAD"):
        assert word not in q["words"]


def test_the_remesh_hands_mmgs_the_ridge_angle_asked(tmp_path, monkeypatch):
    from meshpipeline.cad.alpha_wrap import remesh as RM
    seen: list = []

    def fake_refs(exe, workdir, V, F, ref, sv, bounds, *, hmin, hmax, timeout, ridge=RM.RIDGE_DEG):
        seen.append(ridge)
        return np.asarray(V, float), np.asarray(F, np.int64), np.zeros(len(F), np.int64)
    monkeypatch.setattr(RM, "_mmgs_refs", fake_refs)
    V, F = _box([0, 0, 0], 40)
    for ridge in (None, DI.RIDGE_DEG):
        try:
            RM.remesh(V, F, tmp_path / "r", hmax=8.0, hmin=0.5, thin_floor=0.0, timeout=60, ridge_deg=ridge,
                      exe="mmgs")
        except Exception:  # noqa: BLE001 - only the ridge handed to mmgs is under test here
            pass
    assert seen[:1] == [RM.RIDGE_DEG] and DI.RIDGE_DEG in seen
