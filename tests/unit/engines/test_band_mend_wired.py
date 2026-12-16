# Responsibility: Verify the hex core runs its band mend only when a non-orthogonality limit is asked and a sound mesh is past it, puts the points back when the check comes back worse, and the engineer's limits row says the closest reached and why.
# Boundaries: checkMesh and the mend stood in for; no OpenFOAM.
from __future__ import annotations

import json

from meshpipeline.engineer.routes import hexcore as HC
from meshpipeline.engines.bodyfit import band_mend as BM
from meshpipeline.engines.bodyfit import runner as R


def _case(tmp_path, limits):
    pm = tmp_path / "constant" / "polyMesh"
    pm.mkdir(parents=True)
    (pm / "points").write_text("points as built")
    (tmp_path / "bodyfit_spec.json").write_text(json.dumps({"_limits": limits}))
    return tmp_path


def test_no_limit_asked_or_already_under_it_runs_no_mend(tmp_path, monkeypatch):
    ws = _case(tmp_path, {})
    monkeypatch.setattr(BM, "mend_non_ortho", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran")))
    q, rec = R._band_mended(ws, {"max_non_ortho": 69.0}, {}, bashrc="")
    assert rec == {} and not (ws / R.BAND_MEND_FILE).exists()
    (ws / "bodyfit_spec.json").write_text(json.dumps({"_limits": {"max_non_ortho": 70}}))
    assert R._band_mended(ws, {"max_non_ortho": 69.0}, {}, bashrc="")[1] == {}


def test_a_mend_that_checks_worse_is_put_back(tmp_path, monkeypatch):
    ws = _case(tmp_path, {"max_non_ortho": 65})

    def mend(case, lim):
        (case / "constant" / "polyMesh" / "points").write_text("points moved")
        return {"changed": True, "limit_deg": lim, "faces_over_before": 14, "faces_over_after": 1}
    monkeypatch.setattr(BM, "mend_non_ortho", mend)
    checks = iter([{"fatal": ["bad"]}, {"max_non_ortho": 69.25, "failed_checks": 0}])
    monkeypatch.setattr(R, "_check", lambda ws, bashrc: next(checks))
    q, rec = R._band_mended(ws, {"max_non_ortho": 69.25, "failed_checks": 0}, {}, bashrc="")
    assert (ws / "constant" / "polyMesh" / "points").read_text() == "points as built"
    assert rec["band_mend"]["undone"] and not rec["band_mend"]["changed"] and q["max_non_ortho"] == 69.25


def test_the_limits_row_says_the_closest_reached_and_why(tmp_path, monkeypatch):
    ws = _case(tmp_path, {"max_non_ortho": 65})

    def mend(case, lim):
        (case / "constant" / "polyMesh" / "points").write_text("points moved")
        return {"changed": True, "limit_deg": lim, "faces_over_before": 14, "faces_over_after": 1, "points_moved": 17,
                "max_before": 69.25, "max_after": 68.34,
                "left": [{"face": 5, "why": "its far corners are on the layer top and the join"}]}
    monkeypatch.setattr(BM, "mend_non_ortho", mend)
    monkeypatch.setattr(R, "_check", lambda ws, bashrc: {"max_non_ortho": 68.34, "failed_checks": 0})
    q, rec = R._band_mended(ws, {"max_non_ortho": 69.25, "failed_checks": 0}, {}, bashrc="")
    assert rec["band_mend"]["changed"] and q["max_non_ortho"] == 68.34
    row = {"id": "C9", "note": "limits", "done": True}
    plan = {"_limits": {"max_non_ortho": 65.0}, "_limits_id": "C9"}
    out = HC._limits_built(ws, plan, q, [row])
    assert out["max_non_ortho"]["met"] is False and out["max_non_ortho"]["mend"]["faces_over_after"] == 1
    assert "13 of the 14" in row["note"] and "closest it reaches is 68.3 degrees" in row["note"]
    assert not row["done"]
