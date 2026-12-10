"""UNIT-7: the delivered mesh is the size of the part the user confirmed, on every route.

A Rhino STEP propeller that states inches was confirmed on the check at 500 mm across; its run read the file as
millimetres and meshed a 19.7 mm propeller, which passed. Before meshing the run now reads the file in the unit that
makes it the confirmed size (said); after meshing the wall is held to the confirmed size and a mesh at another size is
never delivered as passed."""
from __future__ import annotations

import dataclasses
import json

import pytest

from meshpipeline.contracts.true_size import PLAIN_FACTORS, judge, mm_words, plain_factor

CONFIRMED = [383.5, 442.9, 22.9]


def test_plain_unit_factors_are_every_ratio_between_two_units():
    for k in (25.4, 1 / 25.4, 1000, 0.001, 304.8, 12, 10, 2.54, 1e6, 3.2808):
        assert plain_factor(k) is not None, k
    for k in (1.0, 1.3, 1.7, 5.0, 60.0):
        assert plain_factor(k) is None, k
    assert all(f > 0 for f in PLAIN_FACTORS)


def test_judge_reads_a_wrap_or_layers_as_the_part_and_a_unit_factor_as_the_unit():
    assert judge(CONFIRMED, [380.0, 445.0, 30.0]).status == "match"          # layers, a snapped wall
    assert judge(CONFIRMED, [v * 0.85 for v in CONFIRMED]).status == "match"  # a wrap rounds the tips in
    v = judge(CONFIRMED, [v / 25.4 for v in CONFIRMED])
    assert v.status == "unit_factor" and abs(v.factor - 1 / 25.4) < 1e-9 and v.wrong
    assert judge(CONFIRMED, [v * 1000 for v in CONFIRMED]).status == "unit_factor"
    assert judge(CONFIRMED, [v * 1.6 for v in CONFIRMED]).status == "near"
    assert not judge(CONFIRMED, [v * 1.6 for v in CONFIRMED]).wrong
    assert judge(CONFIRMED, [v * 5 for v in CONFIRMED]).status == "mismatch"
    assert judge(None, CONFIRMED).status == "unmeasured" and judge(CONFIRMED, None).status == "unmeasured"


def test_an_internal_passage_may_be_smaller_than_its_part_but_never_a_unit_factor_smaller():
    assert judge(CONFIRMED, [40.0, 300.0, 15.0], inside=True).status == "match"
    assert judge(CONFIRMED, [v / 25.4 for v in CONFIRMED], inside=True).status == "unit_factor"
    assert judge(CONFIRMED, [v * 25.4 for v in CONFIRMED], inside=True).status == "unit_factor"


def test_the_words_name_both_sizes():
    v = judge([1200.0, 1350.0, 110.0], [1201.0, 1352.0, 128.0])
    assert v.words() == "Your part: 1,200 x 1,350 x 110 mm; the mesh wall: 1,201 x 1,352 x 128 mm."
    assert mm_words([1.234, 0.5, 12]) == "1.23 x 0.5 x 12 mm"


# --- before meshing: the run's geometry held to the confirmed size --------------------------------------------------

def _materialized(unit="mm", scale=0.001, basis="user_confirmed"):
    from pathlib import Path

    from meshpipeline.contracts.geometry_source import (
        GeometryInterpretationRef,
        GeometrySourceRef,
        MaterializedGeometry,
    )
    ref = GeometrySourceRef(source_id="s1", owner_id="o1", object_key="k", sha256="0" * 64, size_bytes=1,
                            original_filename="rotor.step", suffix_hint=".step")
    interp = GeometryInterpretationRef(interpretation_id="i1", geometry_source_id="s1", unit=unit,
                                       scale_to_metres=scale, basis=basis)
    return MaterializedGeometry(ref=ref, interpretation=interp, local_path=Path("/tmp/rotor.step"))


def _store(monkeypatch, scout=None, confirmed=None):
    from meshpipeline.application import true_size as ts
    stored = {"scout.json": scout or {}, "confirmed.json": confirmed or {}}
    monkeypatch.setattr(ts, "_stored", lambda sid, name: stored.get(name) or {})


def test_a_run_reading_an_inch_file_as_millimetres_is_read_in_inches_and_says_so(monkeypatch):
    from meshpipeline.application import true_size as ts
    # the scout read the file in the inches it states; the check confirmed that size; the session holds mm
    _store(monkeypatch, scout={"facts": {"size_mm": CONFIRMED, "scale_to_m": 0.0254}},
           confirmed={"size_mm": CONFIRMED, "scale_to_m": 0.0254})
    geo, said, v = ts.settle(_materialized(), session_id="sid")
    assert v.status == "unit_factor"
    assert geo.interpretation.unit == "in" and geo.interpretation.scale_to_metres == 0.0254
    assert geo.interpretation.evidence == ts.CORRECTED
    assert said.startswith("Your part was confirmed at 384 x 443 x 23 mm, but its file read in mm makes it "
                           "15 x 17 x 0.902 mm; I read the file in inches")


def test_a_run_at_the_confirmed_size_is_left_as_it_is(monkeypatch):
    from meshpipeline.application import true_size as ts
    # the unit changed after the check and the facts were re-read: confirmed and run agree
    _store(monkeypatch, scout={"facts": {"size_mm": [v / 25.4 for v in CONFIRMED], "scale_to_m": 0.001}},
           confirmed={"size_mm": [v / 25.4 for v in CONFIRMED], "scale_to_m": 0.001})
    m = _materialized()
    geo, said, v = ts.settle(m, session_id="sid")
    assert geo is m and said == "" and v.status == "match"
    # nothing stored and nothing stated: nothing judged, nothing changed
    _store(monkeypatch)
    geo, said, v = ts.settle(m, session_id="sid")
    assert geo is m and v.status == "unmeasured"


def test_the_confirmed_size_falls_back_to_the_requests_part_size(monkeypatch):
    from meshpipeline.application import true_size as ts
    _store(monkeypatch)
    assert ts.confirmed_size_mm("sid", "Flow along x. Part size: 1200 x 1350 x 110 mm. The file is in") == [
        1200.0, 1350.0, 110.0]
    assert ts.confirmed_size_mm("sid", "no size here") is None


# --- after meshing: the delivered wall held to the confirmed size ---------------------------------------------------

def _manifest(sides_mm, *, body=True):
    box = {f"{a}{e}": (v / 1000.0 if e == "max" else 0.0) for a, v in zip("xyz", sides_mm, strict=True)
           for e in ("min", "max")}
    geo = {f"box_{k}": v * 20 for k, v in box.items()}
    if body:
        geo["body_box"] = box
    return {"mesh_units": "m", "geometry": geo}


def test_the_delivered_wall_off_by_a_unit_factor_is_refused_with_both_sizes(monkeypatch, tmp_path):
    from meshpipeline.pipeline import true_size_gate as g
    _store(monkeypatch, confirmed={"size_mm": CONFIRMED})
    state = {"session_id": "sid", "flow_topology": "external",
             "geometry": {"interpretation": {"unit": "mm", "scale_to_metres": 0.001}}}
    v = g.check(state, tmp_path, _manifest([x / 25.4 for x in CONFIRMED]))
    assert v.wrong
    # never a dead end: the unit that fits is named, with how to run it again
    assert g.reason(v, state) == (
        "Your part was confirmed at 384 x 443 x 23 mm, but the mesh wall came out 15 x 17 x 0.902 mm, 25.4 times "
        "smaller - a unit mix-up, so I did not deliver it. Read in inches, the file is your part's size: say \"the "
        "file is in inches\" and run it again, and it is built at that size.")
    assert json.loads((tmp_path / g.FILE).read_text())["reason"] == g.reason(v, state)
    # no unit fits (a factor of 12 from metres): check the unit on the part check, then run it again
    v12 = g.check(state, tmp_path, _manifest([x * 12 for x in CONFIRMED]))
    assert g.reason(v12, state).endswith("Check the unit beside the size on the part check, then run it again.")
    vx = g.check(state, tmp_path, _manifest([x * 5 for x in CONFIRMED]))
    assert vx.status == "mismatch" and g.reason(vx, state).endswith("then run it again.")


def test_the_delivered_wall_at_the_part_size_is_said_beside_the_delivery(monkeypatch, tmp_path):
    from meshpipeline.application.final_result import _mesh_size_line
    from meshpipeline.pipeline import true_size_gate as g
    _store(monkeypatch, confirmed={"size_mm": CONFIRMED})
    v = g.check({"session_id": "sid", "flow_topology": "external"}, tmp_path, _manifest([384.0, 444.0, 31.0]))
    assert v.status == "match"
    rec = g.said(tmp_path)
    assert rec["words"] == "Your part: 384 x 443 x 23 mm; the mesh wall: 384 x 444 x 31 mm."

    @dataclasses.dataclass
    class _Fr:
        mesh_size: dict
        requirement_caveats: tuple = ()
        purpose: str = ""
        engine: str = ""
    line = _mesh_size_line(_Fr({"cells": 1000, "true_size": rec}))
    assert "Your part: 384 x 443 x 23 mm; the mesh wall: 384 x 444 x 31 mm." in line


@pytest.mark.parametrize("topology", ["internal", ""])
def test_a_part_meshed_whole_is_measured_by_the_mesh_bounds(monkeypatch, tmp_path, topology):
    from meshpipeline.pipeline import true_size_gate as g
    _store(monkeypatch, confirmed={"size_mm": [100.0, 50.0, 20.0]})
    man = {"mesh_units": "m", "geometry": {"box_xmin": 0, "box_xmax": 0.1, "box_ymin": 0, "box_ymax": 0.05,
                                           "box_zmin": 0, "box_zmax": 0.02}}
    assert g.check({"session_id": "sid", "flow_topology": topology}, tmp_path, man).status == "match"
    man["geometry"]["box_xmax"] = 100.0
    man["geometry"]["box_ymax"] = 50.0
    assert g.check({"session_id": "sid", "flow_topology": topology}, tmp_path, man).status == "unit_factor"


def test_an_external_mesh_with_no_body_box_is_unmeasured_never_refused(monkeypatch, tmp_path):
    from meshpipeline.pipeline import true_size_gate as g
    _store(monkeypatch, confirmed={"size_mm": CONFIRMED})
    v = g.check({"session_id": "sid", "flow_topology": "external"}, tmp_path, _manifest(CONFIRMED, body=False))
    assert v.status == "unmeasured" and not v.wrong


def test_a_true_size_refusal_is_told_in_its_own_words_and_moves_to_another_engine():
    from meshpipeline.contracts.failure_cause import SEAM_CAUSES, FailureCause, retry_can_help
    from meshpipeline.pipeline import engine_fallback as lad
    assert SEAM_CAUSES["true_size"] is FailureCause.TRUE_SIZE
    assert not retry_can_help(FailureCause.TRUE_SIZE)
    assert lad._LADDER_CLASS[FailureCause.TRUE_SIZE] == lad.ENGINE


def test_an_external_mesh_with_no_body_box_is_measured_on_its_own_wall_patches(monkeypatch, tmp_path):
    import numpy as np

    from meshpipeline.engines import cad_fidelity as CF
    from meshpipeline.pipeline import true_size_gate as g
    _store(monkeypatch, confirmed={"size_mm": CONFIRMED})

    def _surf(lo, hi):
        pts = np.array([lo, [hi[0], lo[1], lo[2]], [lo[0], hi[1], hi[2]], hi], dtype=float)
        return CF.Surface(points=pts, tris=np.array([[0, 1, 2], [1, 3, 2]]))
    wall = _surf([0, 0, 0], [v / 1000.0 for v in CONFIRMED])
    far = _surf([-5, -5, -5], [5, 5, 5])
    monkeypatch.setattr(CF, "mesh_patches", lambda ws: {"propeller": wall, "farfield": far})
    man = {**_manifest(CONFIRMED, body=False), "patch_types": {"propeller": "wall", "farfield": "farfield"}}
    v = g.check({"session_id": "sid", "flow_topology": "external"}, tmp_path, man)
    assert v.status == "match" and max(v.measured_mm) == pytest.approx(442.9)
    monkeypatch.setattr(CF, "mesh_patches", lambda ws: {"propeller": _surf([0, 0, 0], [0.0151, 0.0174, 0.0009]),
                                                        "farfield": far})
    assert g.check({"session_id": "sid", "flow_topology": "external"}, tmp_path, man).status == "unit_factor"


def test_a_run_the_check_corrected_before_meshing_never_reaches_the_refusal(monkeypatch, tmp_path):
    """The after-mesh refusal is a last resort: once the run's file is read in the unit that makes it the confirmed
    size, the wall it stages - and so the wall the mesh is judged by - is the confirmed size."""
    from meshpipeline.application import true_size as ts
    from meshpipeline.pipeline import true_size_gate as g
    _store(monkeypatch, scout={"facts": {"size_mm": CONFIRMED, "scale_to_m": 0.0254}},
           confirmed={"size_mm": CONFIRMED, "scale_to_m": 0.0254})
    geo, said, _ = ts.settle(_materialized(), session_id="sid")
    staged = ts.run_size_mm("sid", geo.interpretation.scale_to_metres)
    assert staged == pytest.approx(CONFIRMED)
    state = {"session_id": "sid", "flow_topology": "external", "geometry": geo.to_state()}
    v = g.check(state, tmp_path, _manifest(staged))
    assert v.status == "match" and not v.wrong
    assert g.said(tmp_path)["words"].endswith(
        "I read the file in inches so the mesh is built at the size confirmed on the check.")
