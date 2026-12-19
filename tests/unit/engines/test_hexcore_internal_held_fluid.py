"""INT-tmp27: a CAD fluid whose volume disagrees with the staged wall's is weighed against the inside wrap's, and meshed
when the two agree (the staged wall was the one in the wrong) - synthetic workspaces, the kernel and the wrap faked."""
from __future__ import annotations

import json

from tests.unit.engines.test_hexcore_internal_local_stops import _find, _stage_ws

_KERNEL = {"ok": False, "code": "volume_off", "volume_m3": 2.47e-6, "staged_volume_m3": 1.08e-4,
           "held_brep": "bodyfit_fluid_held.brep", "problem": {"words": "not the size"}, "caps": [{"name": "inlet"}]}


def _setup(tmp_path, monkeypatch, *, wrap_m3, said, planned, triangle, real_passages=False):
    from meshpipeline.engines.bodyfit import internal as real
    passages = real.passages
    ws, rec, I, kept = _stage_ws(tmp_path, monkeypatch, said)
    if real_passages:
        monkeypatch.setattr(I, "passages", passages)
    # what the run keeps for Opus's builds (STAGED_FLUID) is what used to be planned
    monkeypatch.setattr(I, "keep_staged", lambda ws_, r, f, region, made: planned.append((r, f)))
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    (ws / I.STAGING_FACT).write_text(json.dumps(rec))
    monkeypatch.setattr(I, "stage", lambda *a, **kw: rec)
    monkeypatch.setattr(I, "fluid_job", lambda ws_, r: {"cad": "x"})

    def kernel(ws_, job, guard_s=None):
        (ws_ / FS.HELD_BREP).write_text("solid")
        return dict(_KERNEL)
    monkeypatch.setattr(I, "build_fluid", kernel)
    monkeypatch.setattr(I, "triangle_wall_staging", lambda *a, **kw: (triangle.append(1), None)[1])

    def wrap(ws_, state, why):
        # the wrap writes over the staging, as finish_staging does
        (ws_ / "_internal_stls" / "wall.stl").write_text("wrapped")
        (ws_ / I.STAGING_FACT).write_text(json.dumps({**rec, "source": "inside_wrap"}))
        (ws_ / "inside_wrap_report.json").write_text(json.dumps({"built": True, "volume_mm3": wrap_m3 * 1e9}))
        (ws_ / "passage_wall.stl").write_text("part faces")
        return {**rec, "source": "inside_wrap"}
    monkeypatch.setattr(I, "_inside_wrap_staging", wrap if wrap_m3 else (lambda *a, **kw: None))
    return ws, rec, I, FS


def test_the_kernels_fluid_is_meshed_when_the_wrap_agrees_with_it(tmp_path, monkeypatch):
    said, planned, triangle = [], [], []
    ws, rec, I, FS = _setup(tmp_path, monkeypatch, wrap_m3=2.40e-6, said=said, planned=planned, triangle=triangle)
    _find(I, ws)
    r, f = planned[-1]
    assert not triangle                                     # the staged wall in doubt is never meshed (INT-tmp15)
    assert f["ok"] and f["rule_held"] == I.RULE_HELD_FLUID and f["volume_m3"] == 2.47e-6
    # the wrap's staging is what the run reads (the plan, the fidelity gate): the same space, no longer a wrapped wall
    assert r.get("source") == "cad_fluid" and r.get("staged_by") == I.RULE_HELD_FLUID and "passage_wall" not in r
    assert json.loads((ws / I.STAGING_FACT).read_text())["source"] == "cad_fluid"
    assert (ws / FS.BREP_FILE).read_text() == "solid" and not (ws / FS.HELD_BREP).exists()
    assert (ws / "_internal_stls" / "wall.stl").read_bytes() == b"wrapped"
    assert not (ws / "passage_wall.stl").exists() and not (ws / I.HELD_DIR).exists()
    assert json.loads((ws / FS.RECORD_FILE).read_text())["ok"] is True
    assert "agrees with the CAD's own fluid" in f["notes"][-1]


def test_the_wrap_stands_when_it_agrees_with_the_staged_wall_instead(tmp_path, monkeypatch):
    said, planned, triangle = [], [], []
    ws, rec, I, FS = _setup(tmp_path, monkeypatch, wrap_m3=1.05e-4, said=said, planned=planned, triangle=triangle)
    _find(I, ws)
    r, f = planned[-1]
    assert r.get("source") == "inside_wrap" and f.get("inside_wrap") and not f.get("rule_held")
    assert not (ws / FS.BREP_FILE).exists() and not (ws / I.HELD_DIR).exists()


def test_the_wrap_stands_when_it_keeps_apart_what_the_kernels_solid_joins(tmp_path, monkeypatch):
    # the same volume, but the wrap reads two passages where the kernel's solid is one (a gap narrower than the
    # wrap's reach joins them): the kernel's solid would mesh that gap at about one cell across
    said, planned, triangle = [], [], []
    ws, rec, I, FS = _setup(tmp_path, monkeypatch, wrap_m3=2.40e-6, said=said, planned=planned, triangle=triangle,
                            real_passages=True)
    from meshpipeline.engines.bodyfit import triangle_wall as TW
    two = [{"space": "a"}, {"space": "b"}]
    calls = []
    monkeypatch.setattr(TW, "split_passages",
                        lambda ws_, rec_, patches: (calls.append(1), {"rec": rec_, "spaces": two})[1])
    _find(I, ws)
    r, f = planned[-1]
    assert r.get("source") == "inside_wrap" and not f.get("rule_held") and f.get("spaces") == two
    assert len(calls) == 1                                  # the wrap's passages read once, then used as read
    assert not (ws / FS.BREP_FILE).exists() and not (ws / I.HELD_DIR).exists()


def test_spaces_count():
    from meshpipeline.engines.bodyfit.internal import spaces_count
    assert spaces_count({}) == 1 and spaces_count({"volumes": 2}) == 2
    assert spaces_count({"spaces": [{}, {}, {}], "volumes": 1}) == 3 and spaces_count({"volumes": "x"}) == 1


def test_with_no_wrap_built_the_kernels_sound_fluid_is_meshed_rather_than_nothing(tmp_path, monkeypatch):
    said, planned, triangle = [], [], []
    ws, rec, I, FS = _setup(tmp_path, monkeypatch, wrap_m3=None, said=said, planned=planned, triangle=triangle)
    got = _find(I, ws)
    r, f = planned[-1]
    assert f["ok"] and f["rule_held"] == I.RULE_HELD_FLUID and "built nothing" in f["notes"][-1]
    assert r.get("source") != "inside_wrap"                 # the staging put back as it was
    assert got["ok"]                                        # on to Opus's plan


def test_kernel_and_wrap_agree_band():
    from meshpipeline.engines.bodyfit.internal import kernel_and_wrap_agree
    assert kernel_and_wrap_agree(2.47e-6, 2.40e-6)
    assert not kernel_and_wrap_agree(2.47e-6, 1.08e-4)
    assert not kernel_and_wrap_agree(None, 1.0) and not kernel_and_wrap_agree(1.0, 0.0)
