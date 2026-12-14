# Responsibility: Verify a simplification cannot run unless a deployment opted in, never removes a slot end or a feature at the load case's ends, writes only what the simulation check accepted to a NEW file, and refuses rather than keeping anything else.
# Boundaries: OpenCASCADE builds and defeatures real plates; the simulation check is a fake verifier (the real one runs in tests/native/test_native_simplify_verify.py).
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("OCP")

import meshpipeline.settings.cad_simplify as scfg  # noqa: E402
from meshpipeline.cad.simplify import verify as V  # noqa: E402
from meshpipeline.cad.simplify.contracts import FeatureCandidate, FeatureKind  # noqa: E402
from meshpipeline.cad.simplify.simplify import (  # noqa: E402
    OVERLAP_WHY,
    VOLUME_CAP_WHY,
    SimplifyRefused,
    SimplifyUnavailable,
    eligible,
    simplify_step_file,
)


@pytest.fixture(autouse=True)
def _opted_in(monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", True)


def _write_plate(path: Path, holes=((80.0, 30.0, 4.0), (120.0, 30.0, 2.0))) -> Path:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape()
    for x, y, r in holes:
        plate = BRepAlgoAPI_Cut(plate, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, -1), gp_Dir(0, 0, 1)),
                                                                 r, 12.0).Shape()).Shape()
    from OCP.Interface import Interface_Static
    w = STEPControl_Writer()
    # write.step.unit is PROCESS-GLOBAL (cad/repair/conservative._write_step): another test may
    # have left it at inches, so it is stated here, after the writer registers it
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    w.Transfer(plate, STEPControl_AsIs)
    w.Write(str(path))
    return path


def _holes_in(path: Path) -> list[float]:
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.recognise import recognise
    return sorted(round(c.radius, 6) for c in recognise(_read_shape(path))[0] if c.kind is FeatureKind.hole)


def _verifier(accept, seen=None):
    """A check that accepts the features whose radius is in `accept`, each at a small estimate."""
    def verify(original, simplified, features, *, budget, margin, deadline, max_tets, load=None, prepared=None):
        if seen is not None:
            seen.append({"features": [f.id for f in features], "budget": budget, "margin": margin, "load": load,
                         "simplified_volume": V.volume(simplified), "original_volume": V.volume(original)})
        est = tuple(V.FeatureEstimate(f.id, True, estimate=-1e-5, cut_mismatch=0.0) for f in features)
        ok = {f.id: round(f.radius, 6) in accept for f in features}
        verdicts = tuple(V.FeatureVerdict(f.id, ok[f.id], "accepted" if ok[f.id] else "over_screen", -1e-5)
                         for f in features)
        n = sum(v.accepted for v in verdicts)
        return V.PackageVerdict(verdicts, est, budget, margin, spent=1e-5 * n, estimated_change=-1e-5 * n)
    return verify


# THE KILL SWITCH


def test_switched_off_it_refuses_before_any_kernel_call(tmp_path, monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_ENABLED", False)

    def _no_kernel(*a, **k):
        raise AssertionError("the kernel was reached with simplification off")

    monkeypatch.setattr("meshpipeline.cad.repair.brep._read_shape", _no_kernel)
    with pytest.raises(SimplifyUnavailable, match="CAD_SIMPLIFY_ENABLED"):
        simplify_step_file(tmp_path / "in.step", tmp_path / "out.step", verifier=_verifier({4.0}))


# WHAT IT KEEPS


def test_the_accepted_features_are_removed_into_a_new_file_and_the_input_is_untouched(tmp_path):
    src = _write_plate(tmp_path / "part.step")
    before = src.read_bytes()
    seen: list = []

    report = simplify_step_file(src, tmp_path / "part-simplified.step", verifier=_verifier({4.0, 2.0}, seen))

    assert src.read_bytes() == before
    assert _holes_in(tmp_path / "part-simplified.step") == []
    assert sorted(round(c.radius, 6) for c in report.candidates) == [2.0, 4.0]
    # ONE check, of the part with every chosen feature removed, against the approved budget
    assert len(seen) == 1 and len(seen[0]["features"]) == 2
    assert seen[0]["budget"] == 0.001 and seen[0]["margin"] == 0.5
    assert seen[0]["simplified_volume"] > seen[0]["original_volume"]
    assert {op["status"] for op in report.operations} == {"kept"}
    assert report.diagnostics["t0"]["valid"] and report.diagnostics["t0"]["closed"]


def test_only_what_the_check_accepted_is_kept_rebuilt_from_the_original(tmp_path):
    src = _write_plate(tmp_path / "part.step")

    report = simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({2.0}))

    # the 4 mm hole was rejected, so the written part still has it - and only it
    assert _holes_in(tmp_path / "out.step") == [4.0]
    assert [round(c.radius, 6) for c in report.candidates] == [2.0]
    statuses = {round(op["radius"], 6): (op["status"], op["reason"]) for op in report.operations}
    assert statuses == {4.0: ("rejected", "over_screen"), 2.0: ("kept", "accepted")}


def test_nothing_accepted_is_refused_with_every_verdict_and_no_file(tmp_path):
    src = _write_plate(tmp_path / "part.step")
    with pytest.raises(SimplifyRefused) as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier(set()))
    assert not (tmp_path / "out.step").exists()
    ops = caught.value.measurements["operations"]
    assert {op["status"] for op in ops} == {"rejected"}
    assert caught.value.measurements["verification"]["accepted"] == []


def test_a_feature_at_the_load_cases_end_is_never_removed(tmp_path):
    # a hole 9 mm from the end: inside the 6 mm trimmed band plus its own zone
    src = _write_plate(tmp_path / "part.step", holes=((9.0, 30.0, 2.0), (100.0, 30.0, 3.0)))
    report = simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({2.0, 3.0}))
    assert _holes_in(tmp_path / "out.step") == [2.0]
    skipped = [op for op in report.operations if op["status"] == "skipped"]
    assert [op["reason"] for op in skipped] == ["near_boundary_condition"]


def test_a_part_with_nothing_eligible_is_refused_unsolved(tmp_path):
    src = _write_plate(tmp_path / "part.step", holes=((9.0, 30.0, 2.0),))
    seen: list = []
    with pytest.raises(SimplifyRefused, match="no candidate"):
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({2.0}, seen))
    assert seen == []


def test_a_package_that_moves_too_much_material_is_refused_before_it_is_solved(tmp_path, monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_VOLUME_CHANGE", 1e-6)
    src = _write_plate(tmp_path / "part.step")
    seen: list = []
    with pytest.raises(SimplifyRefused, match="volume") as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0}, seen))
    assert seen == [] and caught.value.measurements["t0"]["volume_change"] > 0


def test_one_large_feature_over_the_volume_cap_does_not_sink_the_small_ones(tmp_path, monkeypatch):
    # the plate is 120,000 mm3: the r4 hole is 0.42% of it, the r2 hole 0.10%, the two together 0.52%
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_VOLUME_CHANGE", 0.003)
    src = _write_plate(tmp_path / "part.step")
    seen: list = []
    report = simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0}, seen))
    assert len(seen) == 1 and len(seen[0]["features"]) == 1          # only the small hole went to the check
    assert _holes_in(tmp_path / "out.step") == [4.0]                  # the large one is still in the part
    assert 0 < report.diagnostics["t0"]["volume_change"] <= 0.003
    big = [r for r in report.operations if r.get("status") == "not_removed"]
    assert len(big) == 1 and big[0]["reason"] == VOLUME_CAP_WHY and big[0]["radius"] == pytest.approx(4.0)


def test_a_trimmed_set_the_kernel_will_not_remove_is_refused_as_a_failed_removal(tmp_path, monkeypatch):
    # over the cap, trimmed to the small hole - whose removal the kernel then refuses: `removal_failed`, never `volume`
    from meshpipeline.cad.simplify import simplify as S
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_VOLUME_CHANGE", 0.003)
    monkeypatch.setattr(S, "_within_volume_cap",
                        lambda shape, removed, sigs, tol, t0, deadline=None, why_none=None, bounds=None:
                        (None, [], dict.fromkeys(removed, "the kernel refused it")))
    src = _write_plate(tmp_path / "part.step")
    with pytest.raises(SimplifyRefused) as err:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0}, []))
    assert err.value.measurements["refusal"] == "removal_failed"
    assert "could not be removed" in str(err.value)


def test_a_first_removal_that_spent_its_clock_still_leaves_the_trim_its_own(tmp_path, monkeypatch):
    # the joint removal took the whole removal clock; the volume cap's smaller set is still tried, on its own slice
    import time

    from meshpipeline.cad.simplify import simplify as S
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_VOLUME_CHANGE", 0.003)
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_REMOVE_S", 1.0)
    real, calls = S.remove_features, []

    def slow_first(*a, **k):
        calls.append(1)
        got = real(*a, **k)
        if len(calls) == 1:
            time.sleep(1.1)                    # the joint removal itself took the clock (it started inside it)
        return got
    monkeypatch.setattr(S, "remove_features", slow_first)
    src = _write_plate(tmp_path / "part.step")
    simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0}, []))
    assert _holes_in(tmp_path / "out.step") == [4.0]                  # the small hole was still removed


def test_a_trim_its_clock_stopped_is_refused_as_late_not_as_too_much_volume(tmp_path, monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_VOLUME_CHANGE", 0.003)
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_REMOVE_S", 0.0)          # no slice at all: nothing smaller is measured
    src = _write_plate(tmp_path / "part.step")
    with pytest.raises(SimplifyRefused, match="could not be removed within the 0 s removal limit") as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0}, []))
    m = caught.value.measurements
    assert m["refusal"] == "late" and m["remove_out_of_time"] == 2


def test_features_measured_over_the_cap_are_the_volume_however_late_their_measuring_ended(tmp_path, monkeypatch):
    # every hole alone is over the cap, and measuring them one at a time ended past the trim's clock: each WAS measured,
    # so the refusal is the volume - never "could not be removed within the removal limit" - and the rows say the cap
    import time

    from meshpipeline.cad.simplify import simplify as S
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_VOLUME_CHANGE", 1e-6)
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_REMOVE_S", 1.0)
    real = S.remove_features

    def slow_single(shape, features, tol, deadline=None, bounds=None, memo=None):
        got = real(shape, features, tol, deadline=deadline)
        if len(features) == 1:
            time.sleep(0.6)                    # one kernel call per feature on a big part
        return got
    monkeypatch.setattr(S, "remove_features", slow_single)
    src = _write_plate(tmp_path / "part.step")
    with pytest.raises(SimplifyRefused) as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0}, []))
    m = caught.value.measurements
    assert m["refusal"] == "volume" and "remove_out_of_time" not in m
    assert {o.get("reason") for o in m["operations"]} == {VOLUME_CAP_WHY}


def test_a_check_that_cannot_run_here_is_unavailable_not_a_refusal(tmp_path):
    src = _write_plate(tmp_path / "part.step")

    def _unavailable(*a, **k):
        raise V.VerifyUnavailable("CalculiX (ccx) is not installed")

    with pytest.raises(SimplifyUnavailable, match="CalculiX"):
        simplify_step_file(src, tmp_path / "out.step", verifier=_unavailable)


def test_a_host_without_the_check_s_tools_is_unavailable_before_the_file_is_read(tmp_path, monkeypatch):
    # nothing is recognised or removed first: the removal's minutes would be spent for an answer known at entry
    monkeypatch.setattr(V, "tools_available", lambda: "CalculiX (ccx) is not installed")
    with pytest.raises(SimplifyUnavailable, match="CalculiX"):
        simplify_step_file(tmp_path / "missing.step", tmp_path / "out.step")


# WHAT IT MAY CHOOSE


def _candidate(fid, kind, cells, *, x=100.0, removable=True, concave=True):
    return FeatureCandidate(id=fid, kind=kind, faces=(1,), radius=2.0, radius_ratio=0.01, concave=concave,
                            area=1.0, centroid=(x, 30.0, 5.0), bbox=(x - 2, 28.0, 0.0, x + 2, 32.0, 10.0),
                            feature_size=0.5, est_surface_cells=cells, removable=removable)


def test_a_slot_end_is_never_chosen_and_the_costliest_go_first_up_to_the_cap():
    lc = V.load_case((0, 0, 0, 200, 60, 10))
    cands = [_candidate("hole0", FeatureKind.hole, 10), _candidate("hole1", FeatureKind.hole, 50),
             _candidate("slot2", FeatureKind.slot_end, 999, removable=False),
             _candidate("blend3", FeatureKind.blend, 30, concave=False)]
    chosen, skipped = eligible(cands, lc, 210.0, max_features=2)
    assert [c.id for c in chosen] == ["hole1", "blend3"]
    assert {s["feature"]: s["reason"] for s in skipped} == {"slot2": "not_removable",
                                                            "hole0": "over_feature_cap"}


def test_an_inside_fillet_is_never_chosen_a_round_on_an_outside_edge_is():
    # squaring an inside fillet leaves a sharp inside corner - a stress singularity the FEA plan must refine
    lc = V.load_case((0, 0, 0, 200, 60, 10))
    cands = [_candidate("fillet0", FeatureKind.blend, 90, concave=True),
             _candidate("round1", FeatureKind.blend, 10, concave=False)]
    chosen, skipped = eligible(cands, lc, 210.0, max_features=24)
    assert [c.id for c in chosen] == ["round1"]
    assert skipped == [{"feature": "fillet0", "reason": "inside_corner"}]


# THE CUSTOMER'S SUPPORTS AND LOADS


def _faces_of(path: Path):
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.recognise import _faces
    return [V.bbox_of(f) for f in _faces(_read_shape(path))[0]]


def test_named_faces_reach_the_check_and_keep_the_features_on_them(tmp_path):
    src = _write_plate(tmp_path / "part.step")
    boxes = _faces_of(src)
    held = next(i for i, b in enumerate(boxes, 1) if abs(b[0]) < 1e-6 and abs(b[3]) < 1e-6)
    bore4 = next(i for i, b in enumerate(boxes, 1) if abs((b[0] + b[3]) / 2 - 80.0) < 0.5 and b[3] - b[0] < 10)
    seen: list = []
    report = simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0}, seen),
                                held_faces=[held], loaded_faces=[bore4])
    assert isinstance(seen[0]["load"], V.UserLoadCase)
    assert report.diagnostics["load_source"] == "user"
    rows = {r["feature"]: r for r in report.operations}
    assert any(r.get("reason") == "near_boundary_condition" and r.get("status") == "skipped" for r in rows.values())
    assert _holes_in(tmp_path / "out.step") == [4.0]              # the loaded bore stays; the small hole went


def test_named_faces_that_do_not_fit_the_part_fall_back_to_the_standard_load_and_say_so(tmp_path):
    src = _write_plate(tmp_path / "part.step")
    seen: list = []
    report = simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0}, seen),
                                held_faces=[1], loaded_faces=[10_000])
    assert isinstance(seen[0]["load"], V.LoadCase)
    assert report.diagnostics["load_source"] == "standard" and "not faces of this part" in report.diagnostics["load_note"]


def _pick(path: Path, k: int, *, name: str | None = None) -> dict:
    """A stage pick of face k (1-based) as the face map would sign it: metres, from a part read in millimetres."""
    from meshpipeline.cad.repair.brep import _read_shape
    sig = V.face_sigs(_read_shape(path))[k - 1][0]
    return {"id": name or f"Face_{k}", "label": "x",
            "sig": {"area_m2": sig.area * 1e-6, "centroid_m": [c * 1e-3 for c in sig.centroid]}}


def _diag_m(path: Path) -> float:
    import math

    from meshpipeline.cad.repair.brep import _read_shape
    b = V.bbox_of(_read_shape(path))
    return math.dist(b[:3], b[3:]) * 1e-3


def test_stage_picks_resolve_to_the_parts_faces_by_number_or_by_what_they_are(tmp_path):
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.simplify import resolve_picks
    src = _write_plate(tmp_path / "part.step")
    shape = _read_shape(src)
    boxes = _faces_of(src)
    end0 = next(i for i, b in enumerate(boxes, 1) if abs(b[0]) < 1e-6 and abs(b[3]) < 1e-6)
    end1 = next(i for i, b in enumerate(boxes, 1) if abs(b[0] - 200) < 1e-6 and abs(b[3] - 200) < 1e-6)
    picks = {"held": [_pick(src, end0)], "loaded": [_pick(src, end1)], "diag_m": _diag_m(src)}
    assert resolve_picks(shape, picks) == ([end0], [end1], "")
    renumbered = {**picks, "held": [_pick(src, end0, name=f"Face_{end1}")]}   # a repaired part's numbering moved
    assert resolve_picks(shape, renumbered) == ([end0], [end1], "")
    wrong = {**picks, "loaded": [{"id": "Face_1", "sig": {"area_m2": 9.0, "centroid_m": [5, 5, 5]}}]}
    held, loaded, note = resolve_picks(shape, wrong)
    assert held == [end0] and loaded == [] and "1 of the marked faces" in note
    assert resolve_picks(shape, {**picks, "diag_m": 0})[2].startswith("the marked faces came without")
    # a loaded pick whose old number now names the held face, but whose shape is the held face too: one face
    # cannot be held and loaded, so it is neither and is counted as not found
    # the picks were made on the upload, whose repair dropped a fin: the extents differ by 15% but the unit does not,
    # so every pick still lands on its face and every protection box where the mark was made
    from meshpipeline.cad.simplify.simplify import pick_boxes
    moved = {**picks, "diag_m": picks["diag_m"] * 1.15}
    assert resolve_picks(shape, moved) == ([end0], [end1], "")
    assert pick_boxes(shape, moved)[0] == pytest.approx(pick_boxes(shape, picks)[0])
    clash = {**picks, "loaded": [_pick(src, end0, name=f"Face_{end1}"), _pick(src, end1)]}
    held, loaded, note = resolve_picks(shape, clash)
    assert held == [] and loaded == [end1] and note == "1 face matched both a held and a loaded mark and was used as neither"


def test_a_pick_on_a_part_of_several_solids_is_its_own_face_by_name_when_another_fits_too():
    # a part of several solids names its faces Part_k_Face_j (cad/fea_assembly): the pick's own face is tried by that
    # name first, as a Face_N one is - so the two faces of a thin plate, which both fit the signature, never drop it
    pytest.importorskip("OCP")
    from OCP.BRep import BRep_Builder
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS_Compound

    from meshpipeline.cad.fea_assembly import global_face_names
    from meshpipeline.cad.simplify.simplify import resolve_picks
    comp, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(comp)
    b.Add(comp, BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 100.0, 100.0, 0.2).Shape())
    b.Add(comp, BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 50), 100.0, 100.0, 0.2).Shape())
    names = global_face_names(comp)
    sigs = [sig for sig, _ in V.face_sigs(comp)]
    # the two big faces of the second plate: same area, centroids 0.2 mm apart - both fit the one signature
    big = [k for k, t in enumerate(sigs, 1) if abs(t.area - 1e4) < 1 and t.centroid[2] > 25]
    assert len(big) == 2 and all(names[k - 1].startswith("Part_2_Face_") for k in big)
    s = 1e-3
    import math
    bb = V.bbox_of(comp)
    picks = {"diag_m": s * math.dist(bb[:3], bb[3:]), "loaded": [], "held": [
        {"id": names[k - 1], "sig": {"area_m2": sigs[k - 1].area * s * s,
                                     "centroid_m": [v * s for v in sigs[k - 1].centroid]}} for k in big]}
    held, loaded, note = resolve_picks(comp, picks)
    assert held == big and note == ""


def test_stage_picks_put_the_check_under_the_customers_load(tmp_path):
    src = _write_plate(tmp_path / "part.step")
    boxes = _faces_of(src)
    end0 = next(i for i, b in enumerate(boxes, 1) if abs(b[0]) < 1e-6 and abs(b[3]) < 1e-6)
    end1 = next(i for i, b in enumerate(boxes, 1) if abs(b[0] - 200) < 1e-6 and abs(b[3] - 200) < 1e-6)
    seen: list = []
    report = simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0}, seen),
                                picks={"held": [_pick(src, end0)], "loaded": [_pick(src, end1)],
                                       "diag_m": _diag_m(src)})
    assert isinstance(seen[0]["load"], V.UserLoadCase) and report.diagnostics["load_source"] == "user"


def _ribbed(fillet_inside: bool, round_outside: bool):
    """A plate with a rib; the rib's two inside corners filleted, its top outside edge rounded - as asked."""
    pytest.importorskip("OCP")
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    part = BRepAlgoAPI_Fuse(BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape(),
                            BRepPrimAPI_MakeBox(gp_Pnt(90, 0, 10), gp_Pnt(110, 60, 30)).Shape()).Shape()
    fillet = BRepFilletAPI_MakeFillet(part)
    ex = TopExp_Explorer(part, TopAbs_EDGE)
    while ex.More():
        c = BRepAdaptor_Curve(TopoDS.Edge_s(ex.Current()))
        a, b = c.Value(c.FirstParameter()), c.Value(c.LastParameter())
        along_y = abs(a.X() - b.X()) < 1e-6 and abs(a.Z() - b.Z()) < 1e-6
        if along_y and fillet_inside and abs(a.Z() - 10) < 1e-6 and min(abs(a.X() - 90), abs(a.X() - 110)) < 1e-6:
            fillet.Add(3.0, TopoDS.Edge_s(ex.Current()))
        if along_y and round_outside and abs(a.Z() - 30) < 1e-6 and abs(a.X() - 110) < 1e-6:
            fillet.Add(3.0, TopoDS.Edge_s(ex.Current()))
        ex.Next()
    return fillet.Shape() if fillet_inside or round_outside else part


def test_squaring_an_inside_fillet_makes_an_inside_corner_and_squaring_an_outside_round_does_not():
    from meshpipeline.cad.simplify.recognise import recognise
    from meshpipeline.cad.simplify.simplify import concave_edge_points, corner_making
    part = _ribbed(fillet_inside=True, round_outside=True)
    assert len(concave_edge_points(_ribbed(False, False))) == 2          # the rib's two sharp inside corners
    assert len(concave_edge_points(part)) == 0                           # filleted, there are none
    cands, _ = recognise(part)
    index = V.face_sigs(part)
    by_kind = {c.concave: c for c in cands if c.kind is FeatureKind.blend}
    for concave, makes in ((True, True), (False, False)):
        c = by_kind[concave]
        squared, why = V.defeature(part, [index[i - 1][1] for i in c.faces])
        assert squared is not None, why
        assert corner_making(part, squared, [c]) == ([c.id] if makes else [])


def _line(x0, x1, y=0.0, n=21):
    return np.c_[np.linspace(x0, x1, n), np.full(n, y), np.zeros(n)]


def _edges(*lines):
    """Sampled inside-corner edges as concave_edge_samples gives them: (points, each point's edge spacing). A line is
    (x0, x1, y) sampled every half radius (the step for radius 1), or (x0, x1, y, spacing)."""
    pts, gaps = [], []
    for x0, x1, y, *gap in lines:
        g = gap[0] if gap else 0.5
        n = max(2, round((x1 - x0) / g) + 1)
        pts.append(_line(x0, x1, y=y, n=n))
        gaps.append(np.full(n, (x1 - x0) / (n - 1)))
    return (np.concatenate(pts), np.concatenate(gaps)) if pts else (np.zeros((0, 3)), np.zeros(0))


def test_a_new_inside_corner_is_found_by_where_it_is_not_by_a_count(monkeypatch):
    # a hole (radius 1 at x = 5) on an old inside-corner edge along x: the edge's two pieces join again when it is
    # filled - an old corner carried across, not a new one - and the kernel may cut an old edge in two. Neither is a
    # new corner. A corner made 3 radii off the old one is, even when the join leaves the edge count unchanged
    from types import SimpleNamespace

    import meshpipeline.cad.simplify.simplify as S
    hole = SimpleNamespace(id="hole0", radius=1.0, bbox=(4.0, -1.0, -1.0, 6.0, 1.0, 1.0))
    shapes = {"pieces": _edges((0, 4, 0), (6, 10, 0)), "joined": _edges((0, 10, 0)),
              "split": _edges((0, 5, 0), (5, 10, 0)),
              "joined+new": _edges((0, 10, 0), (4.5, 5.5, 3.0)),
              # squaring an outside round puts straight pieces where its curved end edge was (nist_ctc_05: 1.8 r)
              "reshaped": _edges((0, 4, 0), (6, 10, 0), (4, 5.8, 0.0)),
              # a long new corner beside the old one - near it everywhere, but 5.5 r of it: new
              "beside": _edges((0, 10, 0), (3.5, 9.0, 2.0)),
              "short beside": _edges((0, 10, 0), (4.5, 6.0, 2.0)),
              # an edge too long to sample every half radius: too sparse to tell, so new - the cap only refuses
              "coarse": _edges((0, 10, 0, 2.5)),
              "none": _edges()}
    seen_boxes: list = []

    def samples(edges, step, box=None):
        seen_boxes.append(list(box))
        return shapes[edges]
    monkeypatch.setattr(S, "concave_edges", lambda shape, near=None: shape)       # the shape's name stands for its edges
    monkeypatch.setattr(S, "concave_edge_samples", samples)
    assert S.corner_making("pieces", "joined", [hole]) == []
    assert S.corner_making("joined", "split", [hole]) == []
    assert S.corner_making("pieces", "joined+new", [hole]) == ["hole0"]
    assert S.corner_making("pieces", "reshaped", [hole]) == []
    assert S.corner_making("joined", "beside", [hole]) == ["hole0"]
    assert S.corner_making("joined", "short beside", [hole]) == []
    assert S.corner_making("joined", "coarse", [hole]) == ["hole0"]
    # no corner before at all: any inside corner after is new
    assert S.corner_making("none", "joined", [hole]) == ["hole0"] and S.corner_making("pieces", "none", [hole]) == []
    # only round the feature: the after-side box padded by CORNER_PAD_RADII, the before side by CORNER_NEW_RADII more
    after_box, before_box = seen_boxes[-3], seen_boxes[-2]             # ("none", "joined"): after, then before
    assert after_box == pytest.approx([2.0, -3.0, -3.0, 8.0, 3.0, 3.0])
    assert before_box == pytest.approx([-0.5, -5.5, -5.5, 10.5, 5.5, 5.5])


def test_each_feature_is_judged_at_its_own_size_and_on_its_own_corners(monkeypatch):
    # a tiny round removed beside a hole never changes the hole's verdict: each feature's box is sampled every half of
    # ITS radius. And two neighbours' reshaped ends are not added up against either: each point counts for the
    # feature nearest it
    from types import SimpleNamespace

    import meshpipeline.cad.simplify.simplify as S
    hole = SimpleNamespace(id="hole0", radius=1.0, bbox=(4.0, -1.0, -1.0, 6.0, 1.0, 1.0))
    tiny = SimpleNamespace(id="tiny", radius=0.01, bbox=(30.0, 0.0, 0.0, 30.02, 0.02, 0.02))
    steps: list = []

    def samples(edges, step, box=None):
        steps.append(step)
        return _edges(*edges)
    monkeypatch.setattr(S, "concave_edges", lambda shape, near=None: shape)
    monkeypatch.setattr(S, "concave_edge_samples", samples)
    old, same = ((0, 10, 0),), ((0, 10, 0),)
    assert S.corner_making(old, same, [hole, tiny]) == []
    assert steps == [0.5, 0.5, 0.005]          # the hole after and before at its own step; the tiny one's box: nothing
    # two rounds side by side, each leaving a 2 r piece of reshaped corner at its end (measured as 5 samples of 0.5):
    # both pieces sit in each one's padded box, 5 r together - but pieces are judged one by one, never added up
    a = SimpleNamespace(id="a", radius=1.0, bbox=(4.0, -1.0, -1.0, 5.0, 1.0, 1.0))
    b = SimpleNamespace(id="b", radius=1.0, bbox=(6.0, -1.0, -1.0, 7.0, 1.0, 1.0))
    ends = ((0, 10, 0), (2.5, 4.5, 1.5), (5.5, 7.5, 1.5))
    assert S.corner_making(old, ends, [a, b]) == []
    # one long corner beside the old one, joined up: new for both
    assert S.corner_making(old, ((0, 10, 0), (2.0, 9.0, 1.5)), [a, b]) == ["a", "b"]


def test_an_edge_the_kernel_cannot_sample_counts_as_new(monkeypatch):
    # a failed curve is placed at its box's middle at an infinite spacing: new wherever it lies, so it can only refuse
    import meshpipeline.cad.simplify.simplify as S
    part = _ribbed(False, False)
    edges = S.concave_edges(part)
    assert edges and all(b is not None for _, b in edges)

    class Broken:
        def __init__(self, *_a):
            raise RuntimeError("no 3D curve")
    import OCP.BRepAdaptor as BA
    monkeypatch.setattr(BA, "BRepAdaptor_Curve", Broken)
    pts, gaps = S.concave_edge_samples(edges, 1.0)
    assert len(pts) == len(edges) and np.all(np.isinf(gaps))


def test_the_corner_sampler_reads_only_the_edges_round_the_features():
    # a real part: a box filters which inside-corner edges are sampled, and each point carries its edge's spacing
    from meshpipeline.cad.simplify.simplify import concave_edge_samples, concave_edges
    part = _ribbed(False, False)                                       # two sharp inside corners along the rib
    edges = concave_edges(part)
    pts, gaps = concave_edge_samples(edges, 1.0)
    assert len(pts) == len(gaps) > 2 and np.all(gaps <= 1.0 + 1e-9)
    far = [1e6, 1e6, 1e6, 2e6, 2e6, 2e6]
    assert len(concave_edge_samples(edges, 1.0, far)[0]) == 0
    lo, hi = pts.min(axis=0), pts.max(axis=0)
    assert len(concave_edge_samples(edges, 1.0, [*lo, *hi])[0]) == len(pts)


# THE CHECK'S OWN CLOCK (CAD_SIMPLIFY_CHECK_S)


def _timed_verifier(seen, *, finished, why="out of time"):
    """A check that records its deadline and verifies only the features whose radius is in `finished`; the clock
    stopped the others' solves (cad/simplify/verify._run's "out of time")."""
    import time

    def verify(original, simplified, features, *, budget, margin, deadline, max_tets, load=None, prepared=None):
        seen.append(deadline - time.monotonic())
        done = {f.id: round(f.radius, 6) in finished for f in features}
        est = tuple(V.FeatureEstimate(f.id, True, estimate=-1e-5, cut_mismatch=0.0) if done[f.id]
                    else V.FeatureEstimate(f.id, False, why=why) for f in features)
        verdicts = tuple(V.FeatureVerdict(f.id, True, "accepted", -1e-5) if done[f.id]
                         else V.FeatureVerdict(f.id, False, "not_verified", None, why) for f in features)
        n = sum(done.values())
        return V.PackageVerdict(verdicts, est, budget, margin, spent=1e-5 * n, estimated_change=-1e-5 * n)
    return verify


def test_the_check_gets_its_own_clock_inside_the_attempts(tmp_path, monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CHECK_S", 7.0)
    src = _write_plate(tmp_path / "part.step")
    seen: list = []
    report = simplify_step_file(src, tmp_path / "out.step", verifier=_timed_verifier(seen, finished={4.0, 2.0}))
    assert 0.0 < seen[0] <= 7.0
    assert report.diagnostics["check_s"] == 7.0 and "check_out_of_time" not in report.diagnostics


def test_a_check_under_the_customers_marks_gets_the_longer_clock(tmp_path, monkeypatch):
    # a small loaded face makes the whole-part bound read as noise, so every feature is solved: the marked load's
    # check has CAD_SIMPLIFY_CHECK_MARKED_S, the standard load's CAD_SIMPLIFY_CHECK_S
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CHECK_S", 7.0)
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CHECK_MARKED_S", 9.0)
    src = _write_plate(tmp_path / "part.step")
    boxes = _faces_of(src)
    held = next(i for i, b in enumerate(boxes, 1) if abs(b[0]) < 1e-6 and abs(b[3]) < 1e-6)
    bore4 = next(i for i, b in enumerate(boxes, 1) if abs((b[0] + b[3]) / 2 - 80.0) < 0.5 and b[3] - b[0] < 10)
    seen: list = []
    report = simplify_step_file(src, tmp_path / "out.step", verifier=_timed_verifier(seen, finished={4.0, 2.0}),
                                held_faces=[held], loaded_faces=[bore4])
    assert report.diagnostics["load_source"] == "user" and report.diagnostics["check_s"] == 9.0
    assert 7.0 < seen[0] <= 9.0
    standard = simplify_step_file(src, tmp_path / "out2.step", verifier=_timed_verifier([], finished={4.0, 2.0}))
    assert standard.diagnostics["check_s"] == 7.0


def test_a_feature_the_clock_did_not_reach_stays_in_the_part(tmp_path):
    src = _write_plate(tmp_path / "part.step")
    report = simplify_step_file(src, tmp_path / "out.step", verifier=_timed_verifier([], finished={2.0}))
    assert _holes_in(tmp_path / "out.step") == [4.0]
    assert report.diagnostics["check_out_of_time"] == 1


def test_a_check_that_ran_out_before_any_verdict_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CHECK_S", 90.0)
    src = _write_plate(tmp_path / "part.step")
    with pytest.raises(SimplifyRefused, match="could not verify the removals within its 90 s limit") as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_timed_verifier([], finished=set()))
    assert not (tmp_path / "out.step").exists()
    assert caught.value.measurements["check_out_of_time"] == 2 and "check_stopped" not in caught.value.measurements


@pytest.mark.parametrize("why", ["the solve ran past its time", "timed out", "piece 3: out of time"])
def test_every_word_the_clock_answers_with_reads_as_out_of_time(tmp_path, monkeypatch, why):
    # a solver past its own deadline says "ran past its time": never told as "would change the result too much"
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CHECK_S", 90.0)
    src = _write_plate(tmp_path / "part.step")
    with pytest.raises(SimplifyRefused, match="could not verify the removals within its 90 s limit") as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_timed_verifier([], finished=set(), why=why))
    assert caught.value.measurements["check_out_of_time"] == 2
    assert "change the result" not in str(caught.value)


# THE REMOVAL'S OWN CLOCK (CAD_SIMPLIFY_REMOVE_S)


def _plate_features(tmp_path):
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.recognise import recognise
    shape = _read_shape(_write_plate(tmp_path / "part.step"))
    cands, diag = recognise(shape)
    sigs = [s for s, _ in V.face_sigs(shape)]
    holes = [c for c in cands if c.kind is FeatureKind.hole]
    return shape, [(c.id, tuple(sigs[i - 1] for i in c.faces)) for c in holes], 1e-5 * diag


def _combined_call_fails(monkeypatch):
    real = V.defeature
    calls: list[int] = []

    def defeature(shape, faces):
        calls.append(len(faces))
        if len(calls) == 1:
            return None, "the kernel refused the set"
        return real(shape, faces)
    monkeypatch.setattr(V, "defeature", defeature)
    return calls


def test_one_at_a_time_removal_starts_no_kernel_call_past_its_deadline(tmp_path, monkeypatch):
    import time

    from meshpipeline.cad.simplify.simplify import REMOVE_LATE_WHY, remove_features
    shape, feats, tol = _plate_features(tmp_path)
    calls = _combined_call_fails(monkeypatch)
    out, removed, failed = remove_features(shape, feats, tol, deadline=time.monotonic() - 1.0)
    assert calls == [] and removed == [] and out is shape             # no kernel call starts past the clock
    assert failed == {fid: REMOVE_LATE_WHY for fid, _ in feats}


class _Kids:
    """A stand-in for simplify_step_file's kernel children: each call answers `answer` and records its budget."""

    def __init__(self, answer):
        self.answer, self.budgets = answer, []

    def call(self, shape, sigs, tol, budget_s):
        self.budgets.append(budget_s)
        return self.answer(shape, sigs, tol)


def test_a_removal_call_the_clock_stopped_leaves_its_features_late_never_failed(tmp_path):
    import time

    from meshpipeline.cad.simplify import simplify as S
    shape, feats, tol = _plate_features(tmp_path)
    kids = _Kids(lambda shape, sigs, tol: (None, "timed out", True))
    token = S._KERNEL.set(kids)
    try:
        out, removed, failed = S.remove_features(shape, feats, tol, deadline=time.monotonic() + 10.0)
    finally:
        S._KERNEL.reset(token)
    assert out is shape and removed == []
    # every call was stopped: each feature it held is late (the clock's words), never "the kernel refused it"
    assert failed == {fid: S.REMOVE_LATE_WHY for fid, _ in feats}
    # each call may run REMOVE_GRACE_S past the removal's clock, never further
    assert kids.budgets and all(10.0 + S.REMOVE_GRACE_S - 1.0 < b <= 10.0 + S.REMOVE_GRACE_S for b in kids.budgets)


def test_a_removal_call_in_a_child_keeps_what_the_child_removed(tmp_path):
    from meshpipeline.cad.simplify import simplify as S
    shape, feats, tol = _plate_features(tmp_path)

    def in_process(shape, sigs, tol):
        faces = V.find_faces(shape, sigs, tol)
        out, why = V.defeature(shape, faces)
        return out, why, False
    kids = _Kids(in_process)
    token = S._KERNEL.set(kids)
    try:
        out, removed, failed = S.remove_features(shape, feats, tol)
    finally:
        S._KERNEL.reset(token)
    assert sorted(removed) == sorted(f for f, _ in feats) and failed == {}
    assert kids.budgets == [float(scfg.CAD_SIMPLIFY_REMOVE_S) + S.REMOVE_GRACE_S]   # no clock: one removal clock


def test_simplify_step_file_removes_in_a_child_and_closes_it_whatever_happens(tmp_path, monkeypatch):
    from meshpipeline.cad.simplify import simplify as S
    calls, closed = [], []
    real_call, real_close = S._KernelChildren.call, S._KernelChildren.close

    def call(self, *a, **k):
        calls.append(1)
        return real_call(self, *a, **k)

    def close(self):
        closed.append(self._pool is not None)
        real_close(self)
    monkeypatch.setattr(S._KernelChildren, "call", call)
    monkeypatch.setattr(S._KernelChildren, "close", close)
    src = _write_plate(tmp_path / "part.step")
    simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0}))
    assert _holes_in(tmp_path / "out.step") == []          # the holes came off, in the child
    assert calls and closed == [True] and S._KERNEL.get() is None
    # a refusal before any removal starts no child, and still closes
    with pytest.raises(SimplifyRefused):
        simplify_step_file(src, tmp_path / "none.step", feature_ids=["nothing-of-this-part"],
                           verifier=_verifier({4.0}))
    assert closed == [True, False] and S._KERNEL.get() is None


def test_without_a_deadline_each_feature_is_removed_alone_after_the_combined_call_fails(tmp_path, monkeypatch):
    from meshpipeline.cad.simplify.simplify import remove_features
    shape, feats, tol = _plate_features(tmp_path)
    calls = _combined_call_fails(monkeypatch)
    _, removed, failed = remove_features(shape, feats, tol)
    assert len(calls) == 1 + len(feats) and sorted(removed) == sorted(f for f, _ in feats) and failed == {}


@pytest.mark.parametrize(("whys", "refusal"), [
    ({"a": "corner", "b": "late"}, "inside_corner"),   # the redo the corners forced ran past the clock
    ({"a": "corner", "b": "corner"}, "inside_corner"),
    ({"a": "late", "b": "late"}, "late"),
    ({"a": "corner", "b": "kernel"}, "removal_failed"),  # a kernel failure is no corner's doing
])
def test_the_refusal_names_the_corners_when_the_late_ones_were_their_redo(tmp_path, monkeypatch, whys, refusal):
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify import simplify as S
    from meshpipeline.cad.simplify.recognise import recognise
    words = {"corner": S.CORNER_WHY, "late": S.REMOVE_LATE_WHY, "kernel": "the kernel failed"}
    src = _write_plate(tmp_path / "part.step")
    holes = [c.id for c in recognise(_read_shape(src))[0] if c.kind is FeatureKind.hole][:2]
    by = dict(zip(("a", "b"), holes))

    def removed_then_put_back(shape, simplified, removed, by_cid, sigs, tol, failed, deadline=None, bounds=None,
                              assembly=None, memo=None):
        failed.update({by[k]: words[v] for k, v in whys.items()})
        return shape, []
    monkeypatch.setattr(S, "_without_new_corners", removed_then_put_back)
    with pytest.raises(SimplifyRefused) as caught:
        simplify_step_file(src, tmp_path / "out.step", feature_ids=holes, verifier=_verifier({4.0, 2.0}))
    assert caught.value.measurements["refusal"] == refusal
    if whys == {"a": "corner", "b": "late"}:
        assert "inside corner" in str(caught.value) and "removed again" in str(caught.value)


def test_a_part_whose_removal_clock_ran_out_keeps_those_features_and_says_why(tmp_path, monkeypatch):
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_REMOVE_S", 0.0)
    _combined_call_fails(monkeypatch)
    src = _write_plate(tmp_path / "part.step")
    with pytest.raises(SimplifyRefused) as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0}))
    assert not (tmp_path / "out.step").exists()
    assert "removal limit" in str(caught.value) and caught.value.measurements["remove_out_of_time"] == 2
    assert {op["reason"] for op in caught.value.measurements["operations"] if op["status"] == "not_removed"} == {
        "not tried: the removal reached its time limit"}


def test_a_part_the_check_could_never_solve_is_refused_before_any_feature_is_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(V, "tools_available", lambda: "")     # the check could run: it is never reached
    import meshpipeline.cad.simplify.simplify as simplify_module
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_SOLVE_TETS", 10)     # nothing fits
    removals: list = []
    monkeypatch.setattr(simplify_module, "remove_features", lambda *a, **k: removals.append(a) or (None, [], {}))
    src = _write_plate(tmp_path / "part.step")
    with pytest.raises(SimplifyRefused, match="tets") as caught:
        simplify_step_file(src, tmp_path / "out.step")
    assert removals == [] and not (tmp_path / "out.step").exists()
    assert {op["status"] for op in caught.value.measurements["operations"]} >= {"not_verified"}


# MARKED FACES: matched on the part's real extent, kept under any load, and the reason they fell back said


def _cand(fid, bbox, radius=1.0):
    return FeatureCandidate(id=fid, kind=FeatureKind.hole, faces=(1,), radius=radius, radius_ratio=0.01,
                            concave=False, area=1.0, centroid=(0.0, 0.0, 0.0), bbox=bbox, feature_size=1.0,
                            est_surface_cells=10, removable=True)


def test_a_feature_on_or_next_to_a_marked_face_is_kept_under_the_standard_load():
    lc = V.load_case((0, 0, 0, 200, 60, 10))
    near, far = _cand("near", (95, 28, 0, 99, 32, 10)), _cand("far", (40, 28, 0, 44, 32, 10))
    face = (100, 0, 0, 100, 60, 10)                      # a marked face beside "near"
    chosen, skipped = eligible([near, far], lc, 210.0, max_features=24, protect=[face])
    assert [c.id for c in chosen] == ["far"]
    assert skipped == [{"feature": "near", "reason": "on_marked_face"}]
    assert {c.id for c in eligible([near, far], lc, 210.0, max_features=24)[0]} == {"near", "far"}


def test_marks_that_cannot_make_a_load_say_why_and_are_kept_in_code():
    from meshpipeline.cad.simplify import simplify as S
    plate = _plate_shape()
    lc, source, note, kind = S._load_case(plate, [1], [])
    assert (source, kind) == ("standard", S.NOTE_ONE_ROLE) and "held" in note
    lc, source, note, kind = S._load_case(plate, [], [2])
    assert (source, kind) == ("standard", S.NOTE_ONE_ROLE) and "loaded" in note
    lc, source, note, kind = S._load_case(plate, [1], [999])        # not a face of the part
    assert (source, kind) == ("standard", S.NOTE_NO_LOAD)
    assert S._load_case(plate, [], [])[1:] == ("standard", "", "")


def _plate_shape():
    pytest.importorskip("OCP")
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    return BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape()


def test_picks_are_matched_on_the_part_s_real_extent_not_its_quick_box():
    pytest.importorskip("OCP")
    import math

    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.Geom import Geom_Circle
    from OCP.GeomConvert import GeomConvert
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Vec

    from meshpipeline.cad.simplify.simplify import resolve_picks
    edge = BRepBuilderAPI_MakeEdge(GeomConvert.CurveToBSplineCurve_s(
        Geom_Circle(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 1, 0)), 47.5))).Edge()
    disc = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(BRepBuilderAPI_MakeWire(edge).Wire()).Face(),
                                 gp_Vec(0, 11.5, 0)).Shape()
    loose, tight = V.bbox_of(disc), V.tight_bbox_of(disc)
    assert math.dist(loose[:3], loose[3:]) > 1.05 * math.dist(tight[:3], tight[3:])
    # the stage measures the part in metres from its tessellation: the tight extent
    s = 1e-3
    diag_m = s * math.dist(tight[:3], tight[3:])
    picks = {"diag_m": diag_m, "held": [], "loaded": []}
    for k, (sig, _) in enumerate(V.face_sigs(disc), start=1):
        picks["held" if k == 1 else "loaded"].append(
            {"id": f"Face_{k}", "sig": {"area_m2": sig.area * s * s, "centroid_m": [v * s for v in sig.centroid]}})
    held, loaded, note = resolve_picks(disc, picks)
    assert note == "" and held == [1] and sorted(loaded) == list(range(2, len(V.face_sigs(disc)) + 1))


def test_new_corners_are_checked_again_after_every_put_back(monkeypatch):
    from meshpipeline.cad.simplify import simplify as S
    # removing a and b together leaves a corner at a; removing b alone then leaves one at b
    corners = {frozenset("ab"): ["a"], frozenset("b"): ["b"], frozenset(): []}
    monkeypatch.setattr(S, "corner_making", lambda original, shape, feats: corners[frozenset(shape)])
    monkeypatch.setattr(S, "remove_features", lambda shape, feats, tol, deadline=None, bounds=None, memo=None: (frozenset(f for f, _ in feats),
                                                                                       [f for f, _ in feats], {}))
    failed: dict = {}
    shape, removed = S._without_new_corners("orig", frozenset("ab"), ["a", "b"], {"a": "A", "b": "B"},
                                            {"a": (), "b": ()}, 1e-6, failed)
    assert removed == [] and shape == "orig" and failed == {"a": S.CORNER_WHY, "b": S.CORNER_WHY}
    corners[frozenset("b")] = []
    failed = {}
    shape, removed = S._without_new_corners("orig", frozenset("ab"), ["a", "b"], {"a": "A", "b": "B"},
                                            {"a": (), "b": ()}, 1e-6, failed)
    assert removed == ["b"] and failed == {"a": S.CORNER_WHY}


def test_a_corner_left_by_removing_only_the_accepted_features_refuses_the_part(tmp_path, monkeypatch):
    from meshpipeline.cad.simplify import simplify as S
    src = _write_plate(tmp_path / "part.step")
    calls = []

    def corners(original, shape, feats):
        calls.append([f.id for f in feats])
        return [feats[0].id] if len(calls) > 1 else []      # clean together, a corner once rebuilt alone
    monkeypatch.setattr(S, "corner_making", corners)
    with pytest.raises(SimplifyRefused, match="removing only the accepted features") as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0}))
    assert not (tmp_path / "out.step").exists() and caught.value.measurements["rebuild_corners"]


def test_the_refusals_before_the_check_record_why(tmp_path, monkeypatch):
    monkeypatch.setattr(V, "tools_available", lambda: "")     # the check could run: it is never reached
    src = _write_plate(tmp_path / "part.step")
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_SOLVE_TETS", 10)
    with pytest.raises(SimplifyRefused) as caught:
        simplify_step_file(src, tmp_path / "a.step")
    assert caught.value.measurements["refusal"] == "too_large"
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_SOLVE_TETS", 500_000)
    with pytest.raises(SimplifyRefused) as caught:
        simplify_step_file(src, tmp_path / "b.step", feature_ids=["nothing-of-this-part"])
    assert caught.value.measurements["refusal"] == "no_candidates"


def test_a_mark_that_could_not_be_found_still_keeps_the_features_beside_it(tmp_path):
    # held and loaded resolve, so the check solves under the customer's load; a third mark, on the 4 mm hole, is lost
    src = _write_plate(tmp_path / "part.step")
    boxes = _faces_of(src)
    end0 = next(i for i, b in enumerate(boxes, 1) if abs(b[0]) < 1e-6 and abs(b[3]) < 1e-6)
    end1 = next(i for i, b in enumerate(boxes, 1) if abs(b[0] - 200) < 1e-6 and abs(b[3] - 200) < 1e-6)
    lost = {"id": "Face_999", "sig": {"area_m2": 2e-5, "centroid_m": [0.080, 0.030, 0.005]}}   # at the hole, wrong area
    picks = {"held": [_pick(src, end0)], "loaded": [_pick(src, end1), lost], "diag_m": _diag_m(src)}
    seen: list = []
    with pytest.raises(SimplifyRefused) as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier(set(), seen), picks=picks)
    m = caught.value.measurements
    assert m["load_source"] == "user" and m["load_note_kind"] == "picks_lost"
    rows = {r["feature"]: r for r in m["operations"]}
    kept = [fid for fid, r in rows.items() if r.get("reason") == "on_marked_face"]
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.recognise import recognise
    radius = {c.id: round(c.radius, 3) for c in recognise(_read_shape(src))[0]}
    assert [radius[fid] for fid in kept] == [4.0], rows                      # the hole under the lost mark is kept
    assert not any(fid in call["features"] for call in seen for fid in kept)  # and never offered to the check


def test_a_face_picked_with_a_note_keeps_its_feature_and_leaves_the_load_alone(tmp_path):
    # NOTE-17: a size asked for the 4 mm hole's face in a note (application/pipeline_run._with_noted_faces). It is
    # kept under the standard load - a noted face is neither a support nor a load, and says nothing about the load
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.recognise import recognise
    src = _write_plate(tmp_path / "part.step")
    found = recognise(_read_shape(src))[0]
    hole = next(c for c in found if round(c.radius, 3) == 4.0)
    picks = {"noted": [_pick(src, hole.faces[0])], "noted_diag_m": _diag_m(src)}
    seen: list = []
    with pytest.raises(SimplifyRefused) as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier(set(), seen), picks=picks)
    m = caught.value.measurements
    assert m["load_source"] == "standard" and "load_note" not in m and "marks_lost" not in m
    kept = [r["feature"] for r in m["operations"] if r.get("reason") == "on_marked_face"]
    assert kept == [hole.id], m["operations"]
    assert not any(hole.id in call["features"] for call in seen)
    assert seen, "the other features were still checked"


def test_a_noted_face_that_could_not_be_placed_refuses_before_anything_is_read(tmp_path):
    # application/pipeline_run._with_noted_faces could not place a face picked in the notes: its features cannot be
    # kept, so none is removed - refused before the file is even read, never simplified around an unknown face
    seen: list = []
    with pytest.raises(SimplifyRefused, match="picked in the notes") as caught:
        simplify_step_file(tmp_path / "missing.step", tmp_path / "out.step", verifier=_verifier(set(), seen),
                           picks={"noted_lost": True})
    assert caught.value.measurements == {"refusal": "noted_lost"} and not seen
    # the face map could not be read at all: refused the same way, under its own refusal (said as unread)
    with pytest.raises(SimplifyRefused, match="could not be read") as caught:
        simplify_step_file(tmp_path / "missing.step", tmp_path / "out.step", verifier=_verifier(set(), seen),
                           picks={"noted_lost": True, "noted_unread": True})
    assert caught.value.measurements == {"refusal": "noted_unread"} and not seen


def test_a_mark_or_noted_face_no_box_can_be_drawn_for_refuses_before_any_removal(tmp_path):
    # a mark stored without the part's size (a confirmation from before diag_m was kept), or without its face, or a
    # noted face on a map with no size: none can be placed, so none could keep its features - refused, never simplified
    # with the faces the customer marked unprotected (and never the standard load quietly used instead)
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.simplify import pick_boxes
    src = _write_plate(tmp_path / "part.step")
    shape = _read_shape(src)
    face = _pick(src, 1)
    assert pick_boxes(shape, {"held": [face], "loaded": [face]}) == ([], 2)                       # no diag_m
    assert pick_boxes(shape, {"held": [face, {"id": "Face_2"}], "diag_m": _diag_m(src)})[1] == 1   # no sig
    assert pick_boxes(shape, {"held": [{"id": "Face_2", "sig": {"area_m2": 1e-4, "centroid_m": [0, 0]}}],
                              "diag_m": _diag_m(src)})[1] == 1                                    # not a place
    assert pick_boxes(shape, {"noted": [face], "noted_diag_m": 0.0}) == ([], 1)
    for picks in ({"held": [face], "loaded": [_pick(src, 2)]}, {"noted": [face], "noted_diag_m": 0.0}):
        seen: list = []
        with pytest.raises(SimplifyRefused, match="could not be placed") as caught:
            simplify_step_file(src, tmp_path / "out.step", verifier=_verifier(set(), seen), picks=picks)
        assert caught.value.measurements == {"refusal": "marks_unplaced"} and not seen


def test_every_noted_face_is_kept_past_the_marks_cap_each_by_its_own_diagonal(tmp_path):
    # a note's faces have no cap of their own (the notes bound them); the marks keep theirs. Each set is scaled by
    # the diagonal it was measured with: noted faces read in inches beside marks read in metres land where picked
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.simplify import MAX_MARKS, pick_boxes
    src = _write_plate(tmp_path / "part.step")
    shape = _read_shape(src)
    face = _pick(src, 1)
    one, _ = pick_boxes(shape, {"held": [face], "diag_m": _diag_m(src)})
    assert len(pick_boxes(shape, {"held": [face] * (MAX_MARKS + 5), "diag_m": _diag_m(src)})[0]) == MAX_MARKS
    assert pick_boxes(shape, {"noted": [face] * (MAX_MARKS + 5), "noted_diag_m": _diag_m(src)})[1] == 0
    assert len(pick_boxes(shape, {"noted": [face] * (MAX_MARKS + 5), "noted_diag_m": _diag_m(src)})[0]) == MAX_MARKS + 5
    inch = {**face, "sig": {k: ([v * 25.4 for v in val] if isinstance(val, list) else val * 25.4 ** 2
                                if k == "area_m2" else val) for k, val in face["sig"].items()}}
    both, _ = pick_boxes(shape, {"held": [face], "diag_m": _diag_m(src),
                                 "noted": [inch], "noted_diag_m": _diag_m(src) * 25.4})
    assert both[0] == pytest.approx(one[0]) and both[1] == pytest.approx(one[0], abs=1e-6)


def _lost_pick():
    return {"id": "Face_999", "sig": {"area_m2": 2e-5, "centroid_m": [0.080, 0.030, 0.005]}}


def _ends(src):
    boxes = _faces_of(src)
    return (next(i for i, b in enumerate(boxes, 1) if abs(b[0]) < 1e-6 and abs(b[3]) < 1e-6),
            next(i for i, b in enumerate(boxes, 1) if abs(b[0] - 200) < 1e-6 and abs(b[3] - 200) < 1e-6))


def test_one_role_marked_stays_the_reason_when_a_mark_is_also_lost(tmp_path):
    # the customer marked only where it is held: that is why the standard load is used, not the mark that was lost
    src = _write_plate(tmp_path / "part.step")
    end0, _ = _ends(src)
    picks = {"held": [_pick(src, end0), _lost_pick()], "diag_m": _diag_m(src)}
    with pytest.raises(SimplifyRefused) as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier(set(), []), picks=picks)
    m = caught.value.measurements
    assert m["load_source"] == "standard" and m["load_note_kind"] == "one_role" and m["marks_lost"] is True
    assert "only where it is held" in m["load_note"] and "could not be found" in m["load_note"]


def test_a_lost_mark_that_left_one_role_is_the_reason(tmp_path):
    # both roles were marked; the loaded mark was lost, so one role is all that was found: the lost mark is the cause
    src = _write_plate(tmp_path / "part.step")
    end0, _ = _ends(src)
    picks = {"held": [_pick(src, end0)], "loaded": [_lost_pick()], "diag_m": _diag_m(src)}
    with pytest.raises(SimplifyRefused) as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier(set(), []), picks=picks)
    m = caught.value.measurements
    assert m["load_source"] == "standard" and m["load_note_kind"] == "picks_lost" and "marks_lost" not in m


def test_which_lost_marks_are_the_cause():
    from meshpipeline.cad.simplify.simplify import NOTE_NO_LOAD, NOTE_ONE_ROLE, _lost_marks_are_the_cause
    both, held = {"held": [1], "loaded": [1]}, {"held": [1]}
    assert _lost_marks_are_the_cause(both, "user", "")
    assert _lost_marks_are_the_cause(both, "standard", "")            # every mark lost: nothing else to blame
    assert _lost_marks_are_the_cause(both, "standard", NOTE_ONE_ROLE)
    assert not _lost_marks_are_the_cause(held, "standard", NOTE_ONE_ROLE)
    assert not _lost_marks_are_the_cause(both, "standard", NOTE_NO_LOAD)


def test_the_volume_cap_names_what_it_did_not_measure_by_its_own_reason(monkeypatch):
    from meshpipeline.cad.simplify import simplify as S
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_VOLUME_CHANGE", 0.01)
    removed_alone = {"small": 1.001, "big": 1.5}      # volume after removing each alone, against 1.0

    def remove(shape, feats, tol, deadline=None, bounds=None, memo=None):
        ids = [f for f, _ in feats]
        if ids == ["stuck"]:
            return shape, [], {"stuck": "the kernel refused it"}
        return (sum(removed_alone.get(f, 1.0) - 1.0 for f in ids) + 1.0), ids, {}
    monkeypatch.setattr(S, "remove_features", remove)
    monkeypatch.setattr("meshpipeline.cad.simplify.verify.volume", lambda shape: float(shape))
    out = S._within_volume_cap(1.0, ["small", "big", "stuck"], {"small": (), "big": (), "stuck": ()}, 1e-6,
                               {"volume_before": 1.0})
    shape, keep, why = out
    assert keep == ["small"]
    assert why == {"big": S.VOLUME_CAP_WHY, "stuck": "the kernel refused it"}
    # past the removal's clock, what was not measured says so
    out = S._within_volume_cap(1.0, ["small", "big"], {"small": (), "big": ()}, 1e-6, {"volume_before": 1.0},
                               deadline=0.0)
    assert out is None


def test_a_set_inside_the_volume_cap_the_kernel_will_not_remove_is_never_said_as_the_volume(monkeypatch):
    # each fits alone and their sum fits the cap, but the joint removal fails: the trim hands back what failed, and the
    # refusal is `removal_failed` - never "would change the part's volume by more than simplification allows"
    from meshpipeline.cad.simplify import simplify as S
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_VOLUME_CHANGE", 0.01)

    def remove(shape, feats, tol, deadline=None, bounds=None, memo=None):
        ids = [f for f, _ in feats]
        if len(ids) > 1:
            return shape, [], dict.fromkeys(ids, "the kernel refused them together")
        return 1.001, ids, {}
    monkeypatch.setattr(S, "remove_features", remove)
    monkeypatch.setattr("meshpipeline.cad.simplify.verify.volume", lambda shape: float(shape))
    shape, keep, why = S._within_volume_cap(1.0, ["a", "b"], {"a": (), "b": ()}, 1e-6, {"volume_before": 1.0})
    assert shape is None and keep == []
    assert why == {"a": "the kernel refused them together", "b": "the kernel refused them together"}


def test_every_removal_after_the_first_keeps_to_a_clock(monkeypatch):
    # the corner loop's re-removals and the volume cap's final removal: each a kernel call per feature when the joint
    # call fails, so none may run without a deadline
    from meshpipeline.cad.simplify import simplify as S
    seen = []

    def remove(shape, feats, tol, deadline=None, bounds=None, memo=None):
        seen.append(deadline)
        return frozenset(f for f, _ in feats), [f for f, _ in feats], {}
    monkeypatch.setattr(S, "remove_features", remove)
    monkeypatch.setattr(S, "corner_making", lambda original, shape, feats: ["a"] if "a" in shape else [])
    S._without_new_corners("orig", frozenset("ab"), ["a", "b"], {"a": "A", "b": "B"}, {"a": (), "b": ()}, 1e-6, {},
                           deadline=123.0)
    assert seen == [123.0]
    seen.clear()
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_VOLUME_CHANGE", 0.5)
    monkeypatch.setattr("meshpipeline.cad.simplify.verify.volume", lambda shape: 1.0)
    S._within_volume_cap(1.0, ["a"], {"a": ()}, 1e-6, {"volume_before": 1.0}, deadline=1e12)
    assert seen and all(d == 1e12 for d in seen)


def test_a_rebuild_its_clock_stopped_is_refused_as_late(tmp_path, monkeypatch):
    from meshpipeline.cad.simplify import simplify as S
    src = _write_plate(tmp_path / "part.step")
    real, checked = S.remove_features, []

    def remove(shape, feats, tol, deadline=None, bounds=None, memo=None):
        assert deadline is not None
        if checked:                                   # the rebuild after the check: its clock has run out
            return shape, [], {f: S.REMOVE_LATE_WHY for f, _ in feats}
        return real(shape, feats, tol, deadline=deadline)
    monkeypatch.setattr(S, "remove_features", remove)
    verifier = _verifier({4.0})

    def _verify(*a, **k):
        checked.append(1)
        return verifier(*a, **k)
    with pytest.raises(SimplifyRefused, match="removed again within the") as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verify)
    m = caught.value.measurements
    assert m["refusal"] == "late" and m["remove_out_of_time"] >= 1 and not (tmp_path / "out.step").exists()


def test_the_attempts_clock_keeps_a_slice_back_for_the_staging_proof(tmp_path, monkeypatch):
    # the proof that follows gives each staging rung at least 60 s: a check allowed to run to the attempt's last
    # second would leave it a wait its first rung outlasts
    import time

    from meshpipeline.cad.simplify import simplify as S
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_TIMEOUT_S", 300.0)
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_CHECK_S", 10_000.0)      # so the attempt's own deadline is the check's
    src = _write_plate(tmp_path / "part.step")
    verifier, seen = _verifier({4.0}), []

    def _verify(*a, **k):
        seen.append(k["deadline"] - time.monotonic())
        return verifier(*a, **k)
    t0 = time.monotonic()
    simplify_step_file(src, tmp_path / "out.step", verifier=_verify)
    spent = time.monotonic() - t0
    reserve = min(S.STAGING_RESERVE_S, 0.25 * 300.0)
    assert seen and seen[0] <= 300.0 - S.DEADLINE_MARGIN_S - reserve
    assert seen[0] >= 300.0 - S.DEADLINE_MARGIN_S - reserve - spent - 1.0
    # a short clock keeps a quarter of itself back, never all of it: there is still a removal and a check
    seen.clear()
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_TIMEOUT_S", 90.0)
    simplify_step_file(src, tmp_path / "out2.step", verifier=_verify)
    assert seen and seen[0] > 40.0


def test_a_feature_the_kernel_left_half_removed_never_rides_into_the_part(monkeypatch):
    # the joint call takes `a` off but only reshapes `b` (one face gone, one left): the result must be `a` removed
    # again on its own from the original - never the joint shape with `b` half removed and unmeasured
    from meshpipeline.cad.simplify import simplify as S
    from meshpipeline.cad.simplify import verify as V
    original = frozenset({"a1", "b1", "b2", "body"})
    calls = []

    def defeature(shape, faces):
        calls.append(sorted(faces))
        out = set(shape) - set(faces)
        if "b1" in faces:
            out.add("b2")            # the kernel left `b2` behind, `b1` gone: `b` half removed
        return frozenset(out), ""
    monkeypatch.setattr(V, "defeature", defeature)
    monkeypatch.setattr(V, "face_sigs", lambda shape: shape)
    monkeypatch.setattr(V, "find_faces",
                        lambda shape, sigs, tol, index=None: list(sigs) if all(s in shape for s in sigs) else None)
    out, removed, failed = S.remove_features(original, [("a", ["a1"]), ("b", ["b1", "b2"])], 1e-6)
    assert removed == ["a"] and failed == {"b": "the kernel left it in place"}
    assert out == frozenset({"b1", "b2", "body"})                  # `b` whole, as it was
    assert calls == [["a1", "b1", "b2"], ["a1"]]


def test_one_at_a_time_a_feature_the_kernel_left_in_place_is_not_counted_removed(monkeypatch):
    # the joint call fails, so each feature goes alone: `b`'s call "succeeds" with b2 still there - never counted, and
    # its output (b half removed) never taken; `a` after it still comes off the part as it was
    from meshpipeline.cad.simplify import simplify as S
    from meshpipeline.cad.simplify import verify as V
    original = frozenset({"a1", "b1", "b2", "body"})

    def defeature(shape, faces):
        if len(faces) > 2:
            return None, "the joint call failed"
        out = set(shape) - set(faces)
        if "b1" in faces:
            out.add("b2")
        return frozenset(out), ""
    monkeypatch.setattr(V, "defeature", defeature)
    monkeypatch.setattr(V, "face_sigs", lambda shape: shape)
    monkeypatch.setattr(V, "find_faces",
                        lambda shape, sigs, tol, index=None: list(sigs) if all(s in shape for s in sigs) else None)
    out, removed, failed = S.remove_features(original, [("b", ["b1", "b2"]), ("a", ["a1"])], 1e-6)
    assert removed == ["a"] and failed == {"b": "the kernel left it in place"}
    assert out == frozenset({"b1", "b2", "body"})


def test_a_marked_load_with_no_clear_direction_pushes_across_the_tight_box(tmp_path, monkeypatch):
    # both ends loaded: their normals cancel, so the push is across the part's second-longest axis - read off the
    # tight box, as the standard load's is (the quick box reaches B-spline control points and can pick another axis)
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify import verify as V
    src = _write_plate(tmp_path / "part.step")
    shape = _read_shape(src)
    boxes = _faces_of(src)
    end0 = next(i for i, b in enumerate(boxes, 1) if abs(b[0]) < 1e-6 and abs(b[3]) < 1e-6)
    end1 = next(i for i, b in enumerate(boxes, 1) if abs(b[0] - 200) < 1e-6 and abs(b[3] - 200) < 1e-6)
    side = next(i for i in range(1, len(boxes) + 1) if i not in (end0, end1))
    monkeypatch.setattr(V, "tight_bbox_of", lambda s: (0.0, 0.0, 0.0, 10.0, 1.0, 5.0))   # second-longest: z
    lc = V.user_load_case(shape, [side], [end0, end1])
    assert lc.direction == (0.0, 0.0, 1.0)


def test_a_removal_that_took_nothing_off_hands_back_the_part_as_it_was(monkeypatch):
    # every feature left in place: the kernel's output may still be reshaped around them, so it is never handed on
    from meshpipeline.cad.simplify import simplify as S
    from meshpipeline.cad.simplify import verify as V
    original = frozenset({"a1", "body"})
    monkeypatch.setattr(V, "defeature", lambda shape, faces: (frozenset({"a1", "body", "reshaped"}), ""))
    monkeypatch.setattr(V, "face_sigs", lambda shape: shape)
    monkeypatch.setattr(V, "find_faces",
                        lambda shape, sigs, tol, index=None: list(sigs) if all(s in shape for s in sigs) else None)
    out, removed, failed = S.remove_features(original, [("a", ["a1"])], 1e-6)
    assert out is original and removed == [] and failed == {"a": "the kernel left it in place"}


def test_a_lost_mark_protects_its_whole_face_not_a_square_round_its_centre(tmp_path):
    # a long face: the plate's 200 mm side. A square of its area round its centre falls short of its ends; the box the
    # face map stored with the mark covers all of it. A mark stored before (no box) keeps the square
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.simplify import pick_boxes
    src = _write_plate(tmp_path / "part.step")
    shape = _read_shape(src)
    boxes = _faces_of(src)
    side = max(range(1, len(boxes) + 1), key=lambda i: boxes[i - 1][3] - boxes[i - 1][0])
    old = _pick(src, side)
    b = boxes[side - 1]
    new = {**old, "sig": {**old["sig"], "box_m": [v * 1e-3 for v in b]}}
    got = pick_boxes(shape, {"held": [new], "loaded": [], "diag_m": _diag_m(src)})
    assert got == ([pytest.approx(tuple(b), abs=1e-6)], 0)
    square = pick_boxes(shape, {"held": [old], "loaded": [], "diag_m": _diag_m(src)})[0][0]
    assert square[3] - square[0] < b[3] - b[0]
    bad = {**old, "sig": {**old["sig"], "box_m": [1, 1, 1, 0, 0, 0]}}           # an inverted box: the square instead
    assert pick_boxes(shape, {"held": [bad], "loaded": [], "diag_m": _diag_m(src)}) == ([pytest.approx(square)], 0)


def test_a_set_the_kernel_left_whole_is_tried_one_at_a_time(monkeypatch):
    # the joint call "succeeds" but takes nothing off (a reshaped body, every feature still there): each feature is
    # then tried alone, as for a failed joint call - never refused as unremovable on the joint call alone
    from meshpipeline.cad.simplify import simplify as S
    from meshpipeline.cad.simplify import verify as V
    original = frozenset({"a1", "b1", "body"})
    calls = []

    def defeature(shape, faces):
        calls.append(sorted(faces))
        if len(faces) > 1:
            return frozenset(set(shape) | {"reshaped"}), ""
        return frozenset(set(shape) - set(faces)), ""
    monkeypatch.setattr(V, "defeature", defeature)
    monkeypatch.setattr(V, "face_sigs", lambda shape: shape)
    monkeypatch.setattr(V, "find_faces",
                        lambda shape, sigs, tol, index=None: list(sigs) if all(s in shape for s in sigs) else None)
    out, removed, failed = S.remove_features(original, [("a", ["a1"]), ("b", ["b1"])], 1e-6)
    assert removed == ["a", "b"] and failed == {}
    assert out == frozenset({"body"})
    assert calls == [["a1", "b1"], ["a1"], ["b1"]]


def _fake_kernel(monkeypatch, defeature, sizes):
    """remove_features over frozensets of face names: `sizes` gives each name's volume (the body's, a feature's own
    material, or what a bad kernel call cut away), so V.volume is their sum."""
    from meshpipeline.cad.simplify import verify as V
    monkeypatch.setattr(V, "defeature", defeature)
    monkeypatch.setattr(V, "face_sigs", lambda shape: shape)
    monkeypatch.setattr(V, "find_faces",
                        lambda shape, sigs, tol, index=None: list(sigs) if all(s in shape for s in sigs) else None)
    monkeypatch.setattr(V, "volume", lambda shape: float(sum(sizes.get(f, 0.0) for f in shape)))


def test_a_removal_that_took_material_away_where_it_can_only_add_is_not_taken(monkeypatch):
    # the corpus (8 Dec): the kernel called 25 chamfer removals done that took material AWAY - abc_00015106_002's 2.2%
    # of the part. Together, the set is then tried one at a time; alone, the culprit stays and says why
    from meshpipeline.cad.simplify import simplify as S
    original = frozenset({"a1", "b1", "body"})
    sizes = {"body": 1000.0, "filled_a": 1.0, "filled_b": 1.0, "cut": -50.0}

    def defeature(shape, faces):
        out = set(shape) - set(faces)
        out |= {"filled_a"} if "a1" in faces else set()
        out |= {"filled_b", "cut"} if "b1" in faces else set()       # b's removal also cut 50 away
        return frozenset(out), ""
    _fake_kernel(monkeypatch, defeature, sizes)
    bounds = {"a": (True, None), "b": (True, None)}
    out, removed, failed = S.remove_features(original, [("a", ["a1"]), ("b", ["b1"])], 1e-6, bounds=bounds)
    assert removed == ["a"] and out == frozenset({"b1", "body", "filled_a"})
    assert failed == {"b": "removing it took material away (-49), where it can only add"}
    # without bounds (as before): the joint shape is taken, the check left to find it
    out, removed, failed = S.remove_features(original, [("a", ["a1"]), ("b", ["b1"])], 1e-6)
    assert removed == ["a", "b"] and "cut" in out


def test_a_chamfer_removal_that_added_more_than_the_chamfer_holds_is_not_taken(monkeypatch):
    from meshpipeline.cad.simplify import simplify as S
    original = frozenset({"c1", "body"})
    _fake_kernel(monkeypatch, lambda shape, faces: (frozenset({"body", "filled", "bulge"}), ""),
                 {"body": 1000.0, "filled": 0.1, "bulge": 5.0})
    out, removed, failed = S.remove_features(original, [("c", ["c1"])], 1e-6, bounds={"c": (True, 0.2)})
    assert out is original and removed == []
    assert failed == {"c": "removing it moved 5.1 of material, more than it holds (0.2)"}
    # inside its bound, and the kernel's noise the wrong way, are removals
    _fake_kernel(monkeypatch, lambda shape, faces: (frozenset({"body", "filled"}), ""), {"body": 1000.0, "filled": 0.1})
    assert S.remove_features(original, [("c", ["c1"])], 1e-6, bounds={"c": (True, 0.2)})[1] == ["c"]
    _fake_kernel(monkeypatch, lambda shape, faces: (frozenset({"body", "noise"}), ""),
                 {"body": 1000.0, "noise": -1e-4})
    assert S.remove_features(original, [("c", ["c1"])], 1e-6, bounds={"c": (True, 0.2)})[1] == ["c"]


def test_material_bounds_by_kind():
    from meshpipeline.cad.simplify.contracts import FeatureCandidate, FeatureKind
    from meshpipeline.cad.simplify.simplify import CHAMFER_FILL, material_bound

    def cand(kind, concave, radius=1.0, area=10.0):
        return FeatureCandidate(id="x", kind=kind, faces=(1,), radius=radius, radius_ratio=0.01, concave=concave,
                                area=area, centroid=(0, 0, 0), bbox=(0, 0, 0, 1, 1, 1), feature_size=0.5,
                                est_surface_cells=10)
    assert material_bound(cand(FeatureKind.hole, True)) == (True, None)
    assert material_bound(cand(FeatureKind.blend, False)) == (True, None)
    assert material_bound(cand(FeatureKind.blend, True)) == (False, None)
    # an outside chamfer w = 1.4 over 10 mm2 gives back at most w x area / 4 = 3.5: twice that is allowed
    assert material_bound(cand(FeatureKind.chamfer, False, 1.4, 10.0)) == (True, pytest.approx(CHAMFER_FILL * 14.0))
    assert material_bound(cand(FeatureKind.slot_end, True)) == (None, None)


def test_a_part_whose_volume_cannot_be_measured_is_refused_not_passed(monkeypatch):
    from meshpipeline.cad.simplify import simplify as S
    from meshpipeline.cad.simplify import verify as V
    monkeypatch.setattr(V, "volume", lambda shape: 0.0)
    monkeypatch.setattr(V, "is_valid", lambda shape: True)
    monkeypatch.setattr(S, "_solids_closed", lambda shape: (1, True))
    with pytest.raises(S.SimplifyRefused, match="volume could not be measured") as caught:
        S.t0_checks("before", "after")
    # its own refusal, said as the part's volume - never "did not leave a valid solid" of a valid simplified shape
    assert S._t0_kind(caught.value) == "unmeasured"
    from meshpipeline.pipeline.simplify_result import REFUSAL_WORDS
    assert "volume could not be measured" in REFUSAL_WORDS["unmeasured"]
    monkeypatch.setattr(V, "volume", lambda shape: -5.0)               # an inside-out solid reads negative
    with pytest.raises(S.SimplifyRefused) as caught:
        S.t0_checks("before", "after")
    assert S._t0_kind(caught.value) == "unmeasured"


def test_one_feature_whose_call_failed_is_not_asked_again(monkeypatch):
    # one at a time over one feature is the same kernel call again (about 10 s on a large part): asked once
    from meshpipeline.cad.simplify import simplify as S
    from meshpipeline.cad.simplify import verify as V
    original = frozenset({"a1", "body"})
    calls = []

    def defeature(shape, faces):
        calls.append(sorted(faces))
        return None, "the kernel refused"
    monkeypatch.setattr(V, "defeature", defeature)
    monkeypatch.setattr(V, "face_sigs", lambda shape: shape)
    monkeypatch.setattr(V, "find_faces",
                        lambda shape, sigs, tol, index=None: list(sigs) if all(s in shape for s in sigs) else None)
    out, removed, failed = S.remove_features(original, [("a", ["a1"])], 1e-6)
    assert out is original and removed == [] and failed == {"a": "the kernel refused"} and calls == [["a1"]]


def test_a_part_whose_only_features_are_inside_fillets_has_nothing_to_simplify():
    # the attempt skips every inside fillet (inside_corner): inspection never reports one as removable, so such a part
    # is "none" and no attempt is run to refuse it; a hole beside them still is
    from meshpipeline.cad.simplify.contracts import SimplifyStatus, status_from_candidates
    from meshpipeline.cad.simplify.inspect import _summary
    inside = [_candidate("blend1", FeatureKind.blend, 50), _candidate("blend2", FeatureKind.blend, 40)]
    assert status_from_candidates(inside) is SimplifyStatus.none
    assert _summary(inside) == "No feature a simplification could remove."
    outside = _candidate("blend3", FeatureKind.blend, 30, concave=False)
    hole = _candidate("hole4", FeatureKind.hole, 20)
    assert status_from_candidates([*inside, outside]) is SimplifyStatus.candidates
    assert _summary([*inside, outside, hole]).startswith("2 removable features (1 holes, 1 blends, 0 chamfers)")


def test_the_redo_of_a_partial_joint_removal_starts_no_call_past_the_clock(monkeypatch):
    # the joint call took `a` off and left `b`, and finished past the removal clock: redoing `a` alone from the original
    # is another kernel call on the whole part, so it is not started - `a` stays in, as late
    import time

    from meshpipeline.cad.simplify import simplify as S
    from meshpipeline.cad.simplify import verify as V
    original = frozenset({"a1", "b1", "body"})
    calls = []

    def defeature(shape, faces):
        calls.append(sorted(faces))
        time.sleep(0.1)
        return frozenset((set(shape) - set(faces)) | {"b1"}), ""
    monkeypatch.setattr(V, "defeature", defeature)
    monkeypatch.setattr(V, "face_sigs", lambda shape: shape)
    monkeypatch.setattr(V, "find_faces",
                        lambda shape, sigs, tol, index=None: list(sigs) if all(s in shape for s in sigs) else None)
    out, removed, failed = S.remove_features(original, [("a", ["a1"]), ("b", ["b1"])], 1e-6,
                                             deadline=time.monotonic() + 0.05)
    assert calls == [["a1", "b1"]] and out is original and removed == []
    assert failed == {"a": S.REMOVE_LATE_WHY, "b": "the kernel left it in place"}


def test_the_deadline_is_measured_from_the_callers_start(tmp_path, monkeypatch):
    # started_at in the past (the node's clock began before this thread got going): every slice ends that much
    # sooner - the removal's deadline is measured from it, never from entry
    import time

    from meshpipeline.cad.simplify import simplify as S
    seen = []
    real = S.remove_features

    def spy(shape, feats, tol, deadline=None, bounds=None, memo=None):
        seen.append(deadline)
        return real(shape, feats, tol, deadline=deadline)
    monkeypatch.setattr(S, "remove_features", spy)
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_TIMEOUT_S", 200.0)
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_REMOVE_S", 1000.0)          # the attempt's deadline decides, not the slice
    src = _write_plate(tmp_path / "part.step")
    t0 = time.monotonic()
    simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0}, []), started_at=t0 - 120.0)
    # from the caller's start: 200 s less the margin and the reserve, 120 s of them already gone - from entry it
    # would end some 150 s from now
    assert seen and seen[0] < t0 + 100.0


# THE END TRIM BEFORE ANY REMOVAL, IN A CHILD (verify.trim_in_child): a part whose trim hangs is given up on time


def test_a_part_whose_end_trim_does_not_finish_is_refused_before_any_removal(tmp_path, monkeypatch):
    from meshpipeline.cad.simplify import simplify as S
    src = _write_plate(tmp_path / "part.step")
    asked: list = []

    def late(self, shape, lc, diag, budget_s):
        asked.append(budget_s)
        return None, V.TRIM_LATE_WHY, True

    monkeypatch.setattr(S._KernelChildren, "trim", late)
    monkeypatch.setattr(S, "remove_features", lambda *a, **k: (_ for _ in ()).throw(AssertionError("removed")))
    with pytest.raises(SimplifyRefused) as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0}))
    assert caught.value.measurements["refusal"] == "check_trim" and str(caught.value) == V.TRIM_LATE_WHY
    assert len(asked) == 1 and 0.0 < asked[0] <= V.TRIM_TIMEOUT_S
    assert not (tmp_path / "out.step").exists()


def test_the_end_trim_made_in_a_child_is_the_trim_made_here(tmp_path):
    src = _write_plate(tmp_path / "part.step")
    from meshpipeline.cad.repair.brep import _read_shape
    part = _read_shape(src)
    bb = V.bbox_of(part)
    diag = float(np.linalg.norm(np.subtract(bb[3:], bb[:3])))
    lc = V.load_case(V.tight_bbox_of(part))
    pool = V.ChildPool()
    try:
        there, why, late = V.trim_in_child(part, lc, diag, runner=pool.run, budget_s=60.0, work=tmp_path / "t")
    finally:
        pool.close()
    assert why == "" and not late
    assert V.volume(there) == pytest.approx(V.volume(V.trim(V._copy(part), lc, diag)), rel=1e-12)
    assert V.too_large_to_check(part, lc, 10 ** 9, trimmed=there) == ""
    hung, why, late = V.trim_in_child(part, lc, diag, work=tmp_path / "h", budget_s=1.0,
                                      runner=lambda spec, budget_s: {"ok": False, "why": "timed out",
                                                                     "timed_out": True})
    assert hung is None and late and why == V.TRIM_LATE_WHY
    assert not list((tmp_path / "t").glob("*.brep")) and not list((tmp_path / "h").glob("*.brep"))


def test_the_check_is_handed_the_original_the_size_gate_prepared(tmp_path):
    # one trim and one set of wall rays for the gate before the removal and the check after it (verify.prepare)
    from meshpipeline.cad.repair.brep import _read_shape
    src = _write_plate(tmp_path / "part.step")
    handed: list = []
    verifier = _verifier({4.0, 2.0})

    def _verify(*a, **k):
        handed.append(k.get("prepared"))
        return verifier(*a, **k)
    simplify_step_file(src, tmp_path / "out.step", verifier=_verify)
    assert len(handed) == 1 and isinstance(handed[0], V.Prepared)
    p = handed[0]
    assert p.h == V.mesh_size(p.diag, p.wall) and 0 < V.volume(p.trimmed) < V.volume(_read_shape(src))


# AN ASSEMBLY: each solid checked under its own load


def _write_assembly(path: Path) -> Path:
    """Two plates that do not touch, as one STEP: one along x with holes of radius 4 and 2 mid-length; one along y
    with a hole of radius 3 mid-length and one of radius 1.5 just inside its own low end - far from the WHOLE part's
    ends (the whole part's longest axis is x, 0 to 200, and this hole is at x = 180, y = 8)."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.TopoDS import TopoDS_Compound

    def plate(lo, hi, holes):
        s = BRepPrimAPI_MakeBox(gp_Pnt(*lo), gp_Pnt(*hi)).Shape()
        for x, y, r in holes:
            s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, -1), gp_Dir(0, 0, 1)), r,
                                                             12.0).Shape()).Shape()
        return s
    comp, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(comp)
    b.Add(comp, plate((0, 0, 0), (140, 40, 10), [(60, 20, 4.0), (85, 20, 2.0)]))
    b.Add(comp, plate((160, 0, 0), (200, 180, 10), [(180, 90, 3.0), (180, 8, 1.5)]))
    w = STEPControl_Writer()
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    w.Transfer(comp, STEPControl_AsIs)
    w.Write(str(path))
    return path


def test_an_assembly_is_checked_solid_by_solid_and_its_features_are_kept_by_their_own_solid_s_ends(tmp_path):
    src = _write_assembly(tmp_path / "assembly.step")
    seen: list = []
    report = simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0, 3.0}, seen))
    # one check per solid, each under its own solid's load: along x for the first plate, along y for the second
    assert [s["load"].axis for s in seen] == [0, 1]
    assert len(seen) == 2 and len(seen[0]["features"]) == 2 and len(seen[1]["features"]) == 1
    # each solid's own: the original and the simplified volumes are of one plate, never of the whole part
    assert seen[0]["original_volume"] < 140 * 40 * 10 and seen[1]["original_volume"] < 40 * 180 * 10
    d = report.diagnostics
    assert d["verification"]["driver"]["by_solid"] and [s["solid"] for s in d["solids"]] == [0, 1]
    # the small hole by the second plate's own end stays: it would carry that solid's load
    skipped = {op["feature"]: op["reason"] for op in report.operations if op["status"] == "skipped"}
    assert list(skipped.values()) == ["near_boundary_condition"]
    assert sorted(round(c.radius, 6) for c in report.candidates) == [2.0, 3.0, 4.0]
    assert _holes_in(tmp_path / "out.step") == [1.5]
    assert "each of the 2 solids checked under its own test load" in report.summary


def test_a_feature_across_two_solids_is_never_removed_and_its_own_solid_s_load_decides_the_rest():
    lc = V.load_case((0, 0, 0, 200, 180, 10))
    a = _cand("a", (58, 18, 0, 62, 22, 10))
    across = _cand("across", (58, 18, 0, 183, 93, 10))
    end = _cand("end", (178.5, 6.5, 0, 181.5, 9.5, 10))
    own = {"a": (V.load_case((0, 0, 0, 140, 40, 10)), 146.0), "across": None,
           "end": (V.load_case((160, 0, 0, 200, 180, 10)), 185.0)}
    chosen, skipped = eligible([a, across, end], lc, 269.0, max_features=24, load_of=lambda c: own[c.id])
    assert [c.id for c in chosen] == ["a"]
    assert {s["feature"]: s["reason"] for s in skipped} == {"across": "across_solids",
                                                           "end": "near_boundary_condition"}
    # judged against the whole part's load, the hole at the second plate's own end would have been removed
    assert {c.id for c in eligible([a, end], lc, 269.0, max_features=24)[0]} == {"a", "end"}


def test_an_assembly_whose_every_solid_is_too_large_is_refused_before_any_removal(tmp_path, monkeypatch):
    monkeypatch.setattr(V, "tools_available", lambda: "")
    import meshpipeline.cad.simplify.simplify as simplify_module
    monkeypatch.setattr(scfg, "CAD_SIMPLIFY_MAX_SOLVE_TETS", 10)
    removals: list = []
    monkeypatch.setattr(simplify_module, "remove_features", lambda *a, **k: removals.append(a) or (None, [], {}))
    src = _write_assembly(tmp_path / "assembly.step")
    with pytest.raises(SimplifyRefused, match="tets") as caught:
        simplify_step_file(src, tmp_path / "out.step")
    m = caught.value.measurements
    assert removals == [] and m["refusal"] == "too_large"
    assert [s.get("refused") for s in m["solids"]] == ["too_large", "too_large"]
    assert {op["reason"] for op in m["operations"]} >= {"too_large", "near_boundary_condition"}


def test_a_hole_another_solid_sits_in_stays_and_one_a_neighbour_only_touches_is_removed(tmp_path):
    # the material a removal adds, met with the other solids: the pin shares the filled hole's; the lid, touching the
    # plate's face over both holes, shares nothing
    # a plate with two holes; a pin in the larger; a second plate stacked on top, touching the plate's face over both
    from OCP.BRep import BRep_Builder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.TopoDS import TopoDS_Compound
    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape()
    for x, r in ((80.0, 4.0), (120.0, 2.0)):
        plate = BRepAlgoAPI_Cut(plate, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 30, -1), gp_Dir(0, 0, 1)), r,
                                                                 12.0).Shape()).Shape()
    pin = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(80, 30, 0), gp_Dir(0, 0, 1)), 3.5, 10.0).Shape()
    lid = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 10), gp_Pnt(200, 60, 14)).Shape()
    comp, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(comp)
    for s in (plate, pin, lid):
        b.Add(comp, s)
    w = STEPControl_Writer()
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    w.Transfer(comp, STEPControl_AsIs)
    w.Write(str(tmp_path / "pinned.step"))
    seen: list = []
    report = simplify_step_file(tmp_path / "pinned.step", tmp_path / "out.step", verifier=_verifier({4.0, 2.0}, seen))
    # the pin is ON the hole's axis: kept before any removal as the pin's seat (cad/simplify/occupancy)
    skipped = {op["feature"]: op["reason"] for op in report.operations if op["status"] == "skipped"}
    assert list(skipped.values()) == ["occupied"]
    assert report.diagnostics["occupied"] and not any(op.get("reason") == OVERLAP_WHY for op in report.operations)
    assert sorted(round(c.radius, 6) for c in report.candidates) == [2.0]
    assert _holes_in(tmp_path / "out.step") == [4.0]
    # the check judged only what was removed: the open hole, never the pinned one
    assert [len(s["features"]) for s in seen] == [1]


def _write_compound(path: Path, *shapes) -> Path:
    from OCP.BRep import BRep_Builder
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
    from OCP.TopoDS import TopoDS_Compound
    comp, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(comp)
    for s in shapes:
        b.Add(comp, s)
    w = STEPControl_Writer()
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    w.Transfer(comp, STEPControl_AsIs)
    w.Write(str(path))
    return path


def test_a_round_whose_box_holds_another_solid_is_removed_when_its_fill_never_reaches_it(tmp_path):
    # a hub with a round on its outer rim and a shaft through its bore: the round's box holds the shaft, its filled
    # sliver at the rim shares nothing with it (abc_00018574_000's rounds, which a box test would have kept)
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    # a hub (radius 12) with a collar (radius 20) mid-length, bored through at radius 5; the collar's outer rim at
    # x = 70 rounded - mid-hub, clear of the hub's own ends
    hub = BRepAlgoAPI_Fuse(BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)), 12.0, 120.0).Shape(),
                           BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(50, 0, 0), gp_Dir(1, 0, 0)), 20.0, 20.0).Shape()
                           ).Shape()
    hub = BRepAlgoAPI_Cut(hub, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(-1, 0, 0), gp_Dir(1, 0, 0)), 5.0,
                                                         122.0).Shape()).Shape()
    fillet = BRepFilletAPI_MakeFillet(hub)
    ex = TopExp_Explorer(hub, TopAbs_EDGE)
    while ex.More():
        b = V.bbox_of(ex.Current())
        if abs(b[0] - 70) < 1e-6 and abs(b[3] - 70) < 1e-6 and b[4] - b[1] > 30:     # the collar's outer rim
            fillet.Add(2.0, TopoDS.Edge_s(ex.Current()))
            break
        ex.Next()
    hub = fillet.Shape()
    shaft = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(-20, 0, 0), gp_Dir(1, 0, 0)), 5.0, 160.0).Shape()
    src = _write_compound(tmp_path / "hub.step", hub, shaft)
    seen: list = []
    report = simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({2.0}, seen))
    assert [c.kind for c in report.candidates] == [FeatureKind.blend]
    assert not any(op.get("reason") == OVERLAP_WHY for op in report.operations)


def test_an_assembly_whose_every_removal_pushes_into_another_solid_is_refused_and_says_so(tmp_path):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 60, 10)).Shape()
    plate = BRepAlgoAPI_Cut(plate, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(80, 30, -1), gp_Dir(0, 0, 1)), 4.0,
                                                             12.0).Shape()).Shape()
    # a dowel to ONE SIDE of the hole, off its axis: the axis test does not see it (occupancy), the fill would meet it -
    # the overlap guard is the backstop
    pin = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(82, 30, 0), gp_Dir(0, 0, 1)), 1.5, 10.0).Shape()
    src = _write_compound(tmp_path / "pinned.step", plate, pin)
    seen: list = []
    with pytest.raises(SimplifyRefused, match="push material into another solid") as caught:
        simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0}, seen))
    assert caught.value.measurements["refusal"] == "overlap" and seen == []


# AN ASSEMBLY'S REMOVAL COSTS ITS OWN SOLID, NEVER THE WHOLE ASSEMBLY (simplify._defeature, 13 Dec: 17 of 43 real
# assemblies ran out of the removal clock on whole-shape kernel calls)


def _copies():
    """A plate with a hole, and a copy of it 100 along x sharing its geometry (a STEP instance), as one compound."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS_Compound
    plate = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(20, 20, 5)).Shape()
    plate = BRepAlgoAPI_Cut(plate, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(10, 10, -1), gp_Dir(0, 0, 1)), 3,
                                                             7).Shape()).Shape()
    t = gp_Trsf()
    t.SetTranslation(gp_Vec(100, 0, 0))
    comp, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(comp)
    b.Add(comp, plate)
    b.Add(comp, plate.Moved(TopLoc_Location(t)))
    return comp


def _solids(shape):
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    out, ex = [], TopExp_Explorer(shape, TopAbs_SOLID)
    while ex.More():
        out.append(ex.Current())
        ex.Next()
    return out


def test_a_feature_of_one_placed_copy_comes_off_that_copy_alone_in_place():
    from meshpipeline.cad.simplify.simplify import _solid_groups, remove_features
    comp = _copies()
    sigs = V.face_sigs(comp)
    # the copy's cylindrical face: the hole of the solid at x = 100
    hole = [(sg, f) for sg, f in sigs if V.bbox_of(f)[0] > 50 and abs(V.bbox_of(f)[3] - V.bbox_of(f)[0] - 6) < 0.1]
    assert len(hole) == 1
    groups = _solid_groups(comp, [hole[0][1]])
    assert groups is not None and len(groups) == 1                    # one solid touched
    out, removed, failed = remove_features(comp, [("copy_hole", [hole[0][0]])], 1e-5 * 120)
    assert removed == ["copy_hole"] and not failed
    after = sorted((round(V.bbox_of(s)[0]), round(V.volume(s), 1)) for s in _solids(out))
    full, holed = 20 * 20 * 5, round(20 * 20 * 5 - np.pi * 9 * 5, 1)
    assert after == [(0, holed), (100, float(full))]                 # the copy filled, in place; the original kept


def test_a_part_of_one_solid_is_removed_from_whole_as_before():
    from meshpipeline.cad.simplify.simplify import _solid_groups
    one = _solids(_copies())[0]
    faces = [f for _, f in V.face_sigs(one)]
    assert _solid_groups(one, faces[:1]) is None


def test_an_assembly_solid_the_kernel_cannot_measure_keeps_its_features_and_the_rest_go_on(tmp_path, monkeypatch):
    # so101_arm (13 Dec): a degenerate face crashed the wall measurement of one solid, and the whole part with it
    src = _write_assembly(tmp_path / "assembly.step")
    real = V.prepare

    def prepare(solid, lc, **kw):
        if V.bbox_of(solid)[0] > 150:                                  # the second plate
            raise RuntimeError("Standard_NullObject")
        return real(solid, lc, **kw)
    monkeypatch.setattr(V, "prepare", prepare)
    seen: list = []
    report = simplify_step_file(src, tmp_path / "out.step", verifier=_verifier({4.0, 2.0, 3.0}, seen))
    assert len(seen) == 1 and seen[0]["load"].axis == 0                # only the first plate was checked
    reasons = {op["feature"]: op["reason"] for op in report.operations if op.get("status") == "skipped"}
    assert "check_prepare" in reasons.values()
    assert [s.get("refused") for s in report.diagnostics["solids"]] == [None, "check_prepare"]


# A HOLE ANOTHER SOLID PASSES THROUGH IS ITS SEAT (cad/simplify/occupancy, 13 Dec)


def test_a_hole_with_a_solid_on_its_axis_is_occupied_and_coaxial_holes_of_two_solids_are_a_joint():
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    from meshpipeline.cad.simplify import occupancy as O
    from meshpipeline.cad.simplify.recognise import _faces, recognise

    def plate(z0, z1, holes):
        s = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, z0), gp_Pnt(100, 40, z1)).Shape()
        for x, r in holes:
            s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 20, z0 - 1), gp_Dir(0, 0, 1)), r,
                                                             z1 - z0 + 2).Shape()).Shape()
        return s
    lower = plate(0, 10, [(30, 3.0), (70, 3.0)])
    upper = plate(10, 20, [(30, 3.0)])                                # its hole over the lower's first: a joint
    pin = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(70, 20, 0), gp_Dir(0, 0, 1)), 2.5, 10.0).Shape()   # in the second
    solids = [lower, upper, pin]

    def holes_of(shape, k):
        cands, _ = recognise(shape)
        faces, _ = _faces(shape)
        return [(f"s{k}:{c.id}", k, [faces[i - 1] for i in c.faces]) for c in cands if c.kind is FeatureKind.hole]
    holes = holes_of(lower, 0) + holes_of(upper, 1)
    centre_x = {h[0]: round(V.bbox_of(h[2][0])[0] + 3.0) for h in holes}
    occ = O.occupied(solids, holes, tol=1e-6)
    assert [centre_x[h] for h in occ] == [70.0] and list(occ.values()) == [2]     # the pinned hole, by the pin
    joint = O.joints(holes)
    assert sorted(centre_x[h] for h in joint) == [30.0, 30.0]                    # the two holes at x = 30
    assert O.occupied([lower], holes_of(lower, 0), tol=1e-6) == {}               # one solid: nothing to occupy


# AN ASSEMBLY'S CAP COUNTS ONLY WHAT THE CHECK CAN REACH (framework13_display, 13 Dec: 22 of 24 places on a solid
# too large to check, 170 turned away; 27 of the real assemblies gave places so)


def _assembly_holes(tmp_path):
    """The two-plate assembly (_write_assembly) read back, its holes' (id, signatures) and the plate each is on (the
    x-plate's centres below x = 150)."""
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.recognise import recognise
    shape = _read_shape(_write_assembly(tmp_path / "asm.step"))
    cands, _ = recognise(shape)
    sigs = V.face_sigs(shape)
    holes = [(c.id, tuple(sigs[i - 1][0] for i in c.faces)) for c in cands if c.kind is FeatureKind.hole]
    plate = {c.id: "x" if (c.bbox[0] + c.bbox[3]) / 2 < 150 else "y" for c in cands if c.kind is FeatureKind.hole}
    return shape, holes, plate


def test_an_assemblys_removal_is_its_solids_one_failing_solid_costs_only_its_own(tmp_path, monkeypatch):
    import meshpipeline.cad.simplify.simplify as S
    shape, holes, plate = _assembly_holes(tmp_path)
    assert sorted(plate.values()) == ["x", "x", "y", "y"]
    real = S._defeature_one

    def x_plate_fails(sh, faces, sigs, tol, deadline):
        if V.bbox_of(sh)[0] < 150:                       # every call on the x-plate fails in the kernel
            return None, "defeaturing failed"
        return real(sh, faces, sigs, tol, deadline)
    monkeypatch.setattr(S, "_defeature_one", x_plate_fails)
    out, removed, failed = S.remove_features(shape, holes, 1e-4)
    assert sorted(removed) == sorted(h for h, _ in holes if plate[h] == "y")
    assert sorted(failed) == sorted(h for h, _ in holes if plate[h] == "x")
    assert len(V.solids_of(out)) == 2 and _holes_count(out) == 2       # the y-plate's two holes gone, the x-plate's not


def test_each_solid_removes_on_its_share_of_the_clock_and_a_late_solid_keeps_its_features(tmp_path, monkeypatch):
    import time

    import meshpipeline.cad.simplify.simplify as S
    shape, holes, plate = _assembly_holes(tmp_path)
    seen: list = []

    def record(sh, feats, tol, deadline=None, bounds=None):
        seen.append((len(feats), round(deadline - time.monotonic())))
        if len(seen) == 1:                                  # the first solid runs its share out and past the clock
            return sh, [], dict.fromkeys((fid for fid, _ in feats), S.REMOVE_LATE_WHY)
        return sh, [fid for fid, _ in feats], {}
    monkeypatch.setattr(S, "_remove_together", record)
    S.remove_features(shape, holes, 1e-4, deadline=time.monotonic() + 60)
    assert [n for n, _ in seen] == [2, 2] and 28 <= seen[0][1] <= 30   # half the clock for half the features
    monkeypatch.setattr(S, "_remove_together", lambda sh, feats, tol, deadline=None, bounds=None:
                        (time.sleep(0.05), (sh, [], {}))[1])
    _, removed, failed = S.remove_features(shape, holes, 1e-4, deadline=time.monotonic() + 0.02)
    late = [fid for fid, why in failed.items() if why == S.REMOVE_LATE_WHY]
    assert removed == [] and len(late) == 2                            # the second solid never started: late


def test_a_solid_whose_features_a_round_left_alone_is_not_removed_from_again_even_past_the_clock(tmp_path,
                                                                                                    monkeypatch):
    import time

    import meshpipeline.cad.simplify.simplify as S
    shape, holes, plate = _assembly_holes(tmp_path)
    real, calls = S._remove_together, []

    def counted(sh, feats, tol, deadline=None, bounds=None):
        calls.append(sorted(fid for fid, _ in feats))
        return real(sh, feats, tol, deadline=deadline, bounds=bounds)
    monkeypatch.setattr(S, "_remove_together", counted)
    memo: dict = {}
    _, first, _ = S.remove_features(shape, holes, 1e-4, memo=memo)
    assert len(calls) == 2 and len(first) == 4
    # the next round puts back one x-plate hole: only the x-plate is removed from again; the y-plate's removal is
    # taken as it was, though the clock has run out
    back = next(h for h, _ in holes if plate[h] == "x")
    rest = [h for h in holes if h[0] != back]
    out, again, failed = S.remove_features(shape, rest, 1e-4, deadline=time.monotonic() - 1.0, memo=memo)
    assert len(calls) == 2                                             # no kernel call past the clock
    assert sorted(again) == sorted(h for h, _ in holes if plate[h] == "y")
    assert [h for h, why in failed.items() if why == S.REMOVE_LATE_WHY] == [h for h, _ in rest if plate[h] == "x"]


def test_an_assemblys_inside_corners_are_classified_only_on_the_solids_a_feature_reaches(tmp_path):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt

    import meshpipeline.cad.simplify.simplify as S
    from meshpipeline.cad.repair.brep import _read_shape

    def ell(x0):                                                        # an L-block: one inside corner along z
        block = BRepPrimAPI_MakeBox(gp_Pnt(x0, 0, 0), gp_Pnt(x0 + 40, 40, 10)).Shape()
        return BRepAlgoAPI_Cut(block, BRepPrimAPI_MakeBox(gp_Pnt(x0 + 20, 20, -1), gp_Pnt(x0 + 41, 41, 11)).Shape()
                               ).Shape()
    shape = _read_shape(_write_compound(tmp_path / "asm.step", ell(0.0), ell(160.0)))
    every = S.concave_edges(shape)
    x_plate = [b for b in [V.bbox_of(s) for s in V.solids_of(shape)] if b[0] < 150]
    near_x = S.concave_edges(shape, near=x_plate)
    assert 0 < len(near_x) < len(every)
    assert all(box is None or box[0] < 150 for _, box in near_x)        # the y-plate never classified
    assert len(S.concave_edges(shape, near=[(-10.0, -10.0, -10.0, 300.0, 300.0, 300.0)])) == len(every)


def test_the_overlap_check_keeps_to_the_removal_clock_and_names_what_it_did_not_judge(tmp_path):
    # voron0_minisb_bowden (14 Dec): 302 s of overlap Booleans in four calls, with no clock at all
    import time

    import meshpipeline.cad.simplify.simplify as S
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.recognise import recognise
    shape = _read_shape(_write_assembly(tmp_path / "asm.step"))
    cands, _ = recognise(shape)
    holes = [c for c in cands if c.kind is FeatureKind.hole]
    sigs = V.face_sigs(shape)
    parts = V.solid_parts(shape)
    assembly = S.Assembly(parts, V.face_solids(shape, [p.solid for p in parts]), [g for g, _ in sigs])
    simplified, removed, _ = S.remove_features(shape, [(c.id, tuple(sigs[i - 1][0] for i in c.faces)) for c in holes],
                                               1e-4)
    assert len(removed) == len(holes)
    late: list = []
    assert S.overlap_making(assembly, simplified, holes, 1e-4, deadline=time.monotonic() - 1.0, late=late) == []
    assert sorted(late) == sorted(c.id for c in holes)                  # none judged, every one named late
    late = []
    assert S.overlap_making(assembly, simplified, holes, 1e-4, deadline=time.monotonic() + 600, late=late) == []
    assert late == []                                                   # judged in time: the plates are apart


def test_features_whose_overlap_the_clock_left_unjudged_go_back_as_late_and_the_rounds_end(monkeypatch):
    import meshpipeline.cad.simplify.simplify as S
    by_id = {f: _candidate(f, FeatureKind.hole, 10) for f in ("a", "b", "c")}
    monkeypatch.setattr(S, "corner_making", lambda original, shape, feats: [])
    rounds: list = []

    def overlap(assembly, simplified, feats, tol, seen=None, deadline=None, late=None):
        rounds.append(sorted(f.id for f in feats))
        if len(rounds) == 1:
            late.append("c")                                            # c's solid was not reached in time
            return ["a"]
        return []
    monkeypatch.setattr(S, "overlap_making", overlap)
    monkeypatch.setattr(S, "remove_features", lambda shape, feats, tol, deadline=None, bounds=None, memo=None:
                        ("rebuilt", [f for f, _ in feats], {}))
    failed: dict = {}
    out, kept = S._without_new_corners("shape", "simplified", ["a", "b", "c"], by_id, dict.fromkeys("abc", ()), 1e-4,
                                       failed, deadline=0.0, assembly=object())
    assert kept == ["b"] and rounds == [["a", "b", "c"], ["b"]]
    assert failed == {"a": S.OVERLAP_WHY, "c": S.REMOVE_LATE_WHY}


def test_a_removal_that_failed_on_one_solid_is_not_tried_again_on_its_copies(tmp_path, monkeypatch):
    # pedal_driven_pump (14 Dec): a dozen copies of one solid each spent 52-64 s failing on the same 0.19 mm round
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt

    import meshpipeline.cad.simplify.simplify as S
    from meshpipeline.cad.repair.brep import _read_shape
    from meshpipeline.cad.simplify.recognise import recognise

    def plate(y0, r):
        p = BRepPrimAPI_MakeBox(gp_Pnt(0, y0, 0), gp_Pnt(100, y0 + 40, 10)).Shape()
        return BRepAlgoAPI_Cut(p, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(50, y0 + 20, -1), gp_Dir(0, 0, 1)), r,
                                                            12.0).Shape()).Shape()
    shape = _read_shape(_write_compound(tmp_path / "asm.step", plate(0, 4.0), plate(100, 4.0), plate(200, 3.0)))
    cands, diag = recognise(shape)
    sigs = V.face_sigs(shape)
    holes = [(c.id, tuple(sigs[i - 1][0] for i in c.faces)) for c in cands if c.kind is FeatureKind.hole]
    assert len(holes) == 3
    calls: list = []

    def fails(sh, feats, tol, deadline=None, bounds=None):
        calls.append(V.bbox_of(sh)[1])
        return sh, [], {fid: "defeaturing left the shape unchanged" for fid, _ in feats}
    monkeypatch.setattr(S, "_remove_together", fails)
    _, removed, failed = S.remove_features(shape, holes, 1e-5 * diag, memo={})
    assert removed == [] and len(calls) == 2                     # the first plate and the plate of another hole
    assert sorted(set(failed.values())) == ["defeaturing left the shape unchanged",
                                            "the kernel could not remove it from a copy of this solid"]


def _holes_count(shape) -> int:
    from meshpipeline.cad.simplify.recognise import recognise
    return sum(1 for c in recognise(shape)[0] if c.kind is FeatureKind.hole)


def test_an_assemblys_cap_counts_only_features_on_solids_the_check_can_reach(monkeypatch):
    import time
    from types import SimpleNamespace

    from meshpipeline.cad.simplify.simplify import _prepare_solids
    lc = V.load_case((0, 0, 0, 10, 10, 10))
    parts = [SimpleNamespace(index=k, solid=name, lc=lc, diag=17.0, prepared=None)
             for k, name in enumerate(("big", "small", "never"))]
    prepared: list = []
    monkeypatch.setattr(V, "prepare", lambda solid, lc, trimmed=None: prepared.append(solid) or solid)
    monkeypatch.setattr(V, "too_large_to_check",
                        lambda solid, lc, n, prepared=None: "about 9e6 tets" if solid == "big" else "")
    chosen = [_candidate(f"{w}{i}", FeatureKind.hole, 10) for w in ("b", "s", "n") for i in range(3)]
    solid_of = {c.id: {"b": 0, "s": 1, "n": 2}[c.id[0]] for c in chosen}
    skipped: list = []
    measurements: dict = {}
    kept = _prepare_solids(parts, chosen, skipped, solid_of, kids=None, deadline=time.monotonic() + 60,
                           measurements=measurements, cap=2)
    assert [c.id for c in kept] == ["s0", "s1"]                        # the cap filled by what can be checked
    reasons = {r["feature"]: r["reason"] for r in skipped}
    assert reasons == {"b0": "too_large", "b1": "too_large", "b2": "too_large", "s2": "over_feature_cap",
                       "n0": "over_feature_cap", "n1": "over_feature_cap", "n2": "over_feature_cap"}
    assert prepared == ["big", "small"]                                # a solid past the cap is never prepared
    assert [(r["solid"], r["features"], r.get("refused")) for r in measurements["solids"]] == [
        (0, ["b0", "b1", "b2"], "too_large"), (1, ["s0", "s1"], None)]


def test_an_assembly_whose_every_reached_solid_is_too_large_is_refused_with_its_reason(monkeypatch):
    import time
    from types import SimpleNamespace

    from meshpipeline.cad.simplify.simplify import SimplifyRefused, _prepare_solids
    lc = V.load_case((0, 0, 0, 10, 10, 10))
    parts = [SimpleNamespace(index=0, solid="big", lc=lc, diag=17.0, prepared=None)]
    monkeypatch.setattr(V, "prepare", lambda solid, lc, trimmed=None: solid)
    monkeypatch.setattr(V, "too_large_to_check", lambda solid, lc, n, prepared=None: "about 9e6 tets")
    with pytest.raises(SimplifyRefused, match="9e6") as e:
        _prepare_solids(parts, [_candidate("b0", FeatureKind.hole, 10)], [], {"b0": 0}, kids=None,
                        deadline=time.monotonic() + 60, measurements={}, cap=24)
    assert e.value.measurements["refusal"] == "too_large"


# A FASTENER'S SEAT IS KEPT (cad/simplify/fasteners; owner, 13 Dec: fastener holes are never removed)


def _seat_plate():
    """A plate with a counterbored hole (x 20), a countersunk one (x 60), a plain one rounded at its mouth (x 100) and
    a plain one (x 140) and a blind drilled one, its drill point a cone that narrows (x 180); its candidates and faces as recognise reads them, and the id of the hole at each x."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder
    from OCP.GeomAbs import GeomAbs_Circle
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    from meshpipeline.cad.simplify.recognise import _faces, recognise

    def cyl(x, r, z0, h):
        return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, 20, z0), gp_Dir(0, 0, 1)), r, h).Shape()
    s = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(200, 40, 10)).Shape()
    for tool in (cyl(20, 3.0, -1, 12), cyl(20, 5.5, 6, 5), cyl(60, 3.0, -1, 12),
                 BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(60, 20, 7), gp_Dir(0, 0, 1)), 3.0, 6.5, 3.5).Shape(),
                 cyl(100, 3.0, -1, 12), cyl(140, 3.0, -1, 12), cyl(180, 3.0, 4, 7),
                 BRepPrimAPI_MakeCone(gp_Ax2(gp_Pnt(180, 20, 4), gp_Dir(0, 0, -1)), 3.0, 0.0, 1.8).Shape()):
        s = BRepAlgoAPI_Cut(s, tool).Shape()
    fillet = BRepFilletAPI_MakeFillet(s)
    ex = TopExp_Explorer(s, TopAbs_EDGE)
    while ex.More():
        c = BRepAdaptor_Curve(TopoDS.Edge_s(ex.Current()))
        if c.GetType() == GeomAbs_Circle and abs(c.Circle().Location().X() - 100) < 1e-6 \
                and abs(c.Circle().Location().Z() - 10) < 1e-6:
            fillet.Add(1.0, TopoDS.Edge_s(ex.Current()))
        ex.Next()
    s = fillet.Shape()
    cands, _ = recognise(s)
    faces, _ = _faces(s)
    at = {}
    for c in cands:
        if c.kind is FeatureKind.hole:
            at.setdefault(round((c.bbox[0] + c.bbox[3]) / 2), []).append(c.id)
    return cands, faces, at


def test_a_counterbored_or_countersunk_hole_is_a_seat_a_plain_or_blind_drilled_one_is_not():
    from meshpipeline.cad.simplify import fasteners as F
    cands, faces, at = _seat_plate()
    seats = F.seats(cands, faces, tol=1e-6)
    assert len(at[20]) == 2                               # the recogniser reads a counterbore as a second hole
    assert sorted(seats) == sorted(at[20] + at[60])       # both of the counterbore's, and the countersink's
    assert at[180] and not set(at[180]) & set(seats)      # a drill point's cone narrows: no seat (NIST ftc_06)
    assert not any(k.startswith("blend") for k in seats)  # a plain hole's mouth round is not one by itself


def test_a_round_at_the_mouth_of_an_occupied_hole_or_a_bolt_path_is_a_seat():
    from meshpipeline.cad.simplify import fasteners as F
    cands, faces, at = _seat_plate()
    (h100,), (h140,) = at[100], at[140]
    seats = F.seats(cands, faces, occupied={h100: 1}, joints={h140: f"{h140}'"}, tol=1e-6)
    blend = next(c.id for c in cands if c.kind is FeatureKind.blend)
    assert seats[blend].startswith("the round or chamfer at the mouth of " + h100)
    assert seats[h140] == "a bolt's path through two solids" and h100 not in seats    # occupied: occupancy's own


def test_a_fastener_seat_is_never_chosen():
    lc = V.load_case((0, 0, 0, 200, 60, 10))
    cands = [_candidate("hole0", FeatureKind.hole, 50), _candidate("hole1", FeatureKind.hole, 10)]
    chosen, skipped = eligible(cands, lc, 210.0, max_features=24, seats={"hole0": "a screw head's seat"})
    assert [c.id for c in chosen] == ["hole1"]
    assert skipped == [{"feature": "hole0", "reason": "fastener_seat"}]


def test_an_assembly_is_judged_by_the_solids_its_removal_changed_not_by_one_it_arrived_with_open():
    # 13 Dec: 8 of the 43 real assemblies refused "not valid" / "not a closed solid" for solids no removal touched
    from OCP.BRep import BRep_Builder
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Sewing
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.BRepTools import BRepTools_ReShape
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Compound

    from meshpipeline.cad.simplify.simplify import t0_checks
    box = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), gp_Pnt(40, 20, 10)).Shape()
    plate = BRepAlgoAPI_Cut(box, BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(20, 10, -1), gp_Dir(0, 0, 1)), 3.0,
                                                           12.0).Shape()).Shape()
    # a lid that arrived OPEN: a box with one face left out, made a solid anyway (as real STEP assemblies carry them)
    sew = BRepBuilderAPI_Sewing()
    ex, n = TopExp_Explorer(BRepPrimAPI_MakeBox(gp_Pnt(60, 0, 0), gp_Pnt(80, 20, 10)).Shape(), TopAbs_FACE), 0
    while ex.More():
        if n:                                    # every face but the first
            sew.Add(ex.Current())
        n += 1
        ex.Next()
    sew.Perform()
    shell = TopoDS.Shell_s(TopExp_Explorer(sew.SewedShape(), TopAbs_SHELL).Current())
    lid = BRepBuilderAPI_MakeSolid(shell).Solid()
    comp, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(comp)
    b.Add(comp, plate)
    b.Add(comp, lid)
    # the hole filled: only the plate changes, put back in place
    reshape = BRepTools_ReShape()
    reshape.ModeConsiderLocation = False
    reshape.Replace(_solids(comp)[0], _solids(box)[0])
    after = reshape.Apply(comp)
    m = t0_checks(comp, after)
    assert m["judged"] == "changed solids" and m["closed"] and m["valid"]
    assert m["volume_change"] > 0


def test_solids_put_back_in_place_are_paired_by_place_even_among_identical_copies():
    # 13 Dec: among an assembly's identical screws the faces matched two parts to one solid; a removal that put its
    # solids back in place (by solid, BRepTools_ReShape) is paired by place
    from OCP.BRep import BRep_Builder
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.BRepTools import BRepTools_ReShape
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS_Compound
    comp = _copies()                                   # a holed plate and its copy, sharing their geometry
    parts = V.solid_parts(comp)
    filled = _solids(BRepPrimAPI_MakeBox(gp_Pnt(100, 0, 0), gp_Pnt(120, 20, 5)).Shape())[0]
    reshape = BRepTools_ReShape()
    reshape.ModeConsiderLocation = False
    reshape.Replace(_solids(comp)[1], filled)          # the copy's hole filled, in place
    after = reshape.Apply(comp)
    paired = V._paired_in_place(parts, V.solids_of(after))
    assert paired is not None and paired[0].IsSame(parts[0].solid) and not paired[1].IsSame(parts[1].solid)
    assert V.match_solids(parts, after, {p.index: [] for p in parts}, 1e-6) is not None
    # the same solids in another order: not paired by place (an unchanged one sits at another's place)
    swapped, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(swapped)
    for x in reversed(V.solids_of(comp)):
        b.Add(swapped, x)
    assert V._paired_in_place(parts, V.solids_of(swapped)) is None
    # a changed solid far from its original's place: not paired by place
    far = _solids(BRepPrimAPI_MakeBox(gp_Pnt(500, 0, 0), gp_Pnt(520, 20, 5)).Shape())[0]
    moved = BRepTools_ReShape()
    moved.ModeConsiderLocation = False
    moved.Replace(_solids(comp)[1], far)
    assert V._paired_in_place(parts, V.solids_of(moved.Apply(comp))) is None
