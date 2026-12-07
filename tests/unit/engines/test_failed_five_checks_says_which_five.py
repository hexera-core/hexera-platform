# Responsibility: "Failed 5 mesh checks" reaches the reader as WHICH five, or not at all.
# Owns: finalize.quality_of's checkmesh_failed_names / checkmesh_verdict and their three states.
# Boundaries: parsing the *** lines is foam_exec's; this pins only what survives to the manifest.
"""The five names were parsed, carried, and then read by NOTHING.

`foam_exec.parse_check_mesh` writes the verdict, the count and the `***` lines on every return
path. `conjugate.read_region` puts them on RegionReport. `native._as_dict` carries them across the
container boundary (native.py:2280-2283). And then `grep -c checkmesh` was 0 in finalize.py and 0
in render/mesh_facts.py - two independent stops - so the customer's whole account of a mesh that
failed five checkMesh checks was the words "Did not pass".

THE THREE STATES ARE THE POINT, and an earlier attempt at this was rejected for collapsing them:
it would have published `[]` on a mesh nothing judged, which `_LINE_METRICS` entitles a reader to
read as "judged, and it passed". So

    every region judged, some failed   ->  the names, region-prefixed
    every region judged, none failed   ->  []          (judged and clean)
    ANY region printed no verdict      ->  ABSENT      (nobody judged it)

NOT UNDER THE NAME `checkmesh_failed_checks`. conjugate.py:1581-1594 records that this one key
means the LIST to foam_exec and the COUNT to RegionReport - which is why `_FAILED_COUNT_KEYS` and
`_FAILED_LINE_KEYS` read it by TYPE rather than by name. Publishing a mesh-wide list under that
spelling would rebuild the same ambiguity a layer up.
"""
from __future__ import annotations

import copy

from test_conjugate_row import REPORT, case  # noqa: F401

from meshpipeline.engines.cfmesh_conjugate import finalize as F
from meshpipeline.engines.cfmesh_conjugate.conjugate import FLUID_REGION, SOLID_REGION
from meshpipeline.render import mesh_facts as MF

#: Two of the five the real plate failed, verbatim off its own checkMesh logs.
CONCAVE = "***Concave cells (using face planes) found, number of cells: 1339532"
TETS = "***Error in face tets: 10 faces with low quality or negative volume decomposition tets."


def _report(**per_region) -> dict:
    """The delivered two-region report, with each region's checkMesh reading set explicitly."""
    rep = copy.deepcopy(REPORT)
    for name, fields in per_region.items():
        rep["regions"][name] = {**rep["regions"][name], **fields}
    return rep


def test_the_named_checks_reach_the_manifest_region_prefixed(case):  # noqa: F811
    """The defect. Five checks failed and the only thing published was that something had."""
    q = F.quality_of(case, _report(
        **{FLUID_REGION: {"checkmesh_verdict": "failed", "checkmesh_failed_checks": 2,
                          "checkmesh_errors": [CONCAVE, TETS]},
           SOLID_REGION: {"checkmesh_verdict": "failed", "checkmesh_failed_checks": 1,
                          "checkmesh_errors": [CONCAVE]}}))
    names = q.get("checkmesh_failed_names")
    assert names is not None, "the named checks still do not reach the manifest"
    assert len(names) == 3, names
    assert f"{FLUID_REGION}:{CONCAVE}" in names and f"{SOLID_REGION}:{CONCAVE}" in names, names
    assert f"{FLUID_REGION}:{TETS}" in names, names
    # the same line in each region is a DIFFERENT fact, so the prefix is load-bearing
    assert names.count(f"{FLUID_REGION}:{CONCAVE}") == 1
    assert q["checkmesh_verdict"] == "failed"


def test_a_mesh_every_region_judged_clean_publishes_an_empty_list_not_an_absent_key(case):  # noqa: F811
    """`[]` is a reading: every region was judged and named nothing. It must survive."""
    q = F.quality_of(case, _report(
        **{FLUID_REGION: {"checkmesh_verdict": "ok", "checkmesh_failed_checks": 0,
                          "checkmesh_errors": []},
           SOLID_REGION: {"checkmesh_verdict": "ok", "checkmesh_failed_checks": 0,
                          "checkmesh_errors": []}}))
    assert q.get("checkmesh_failed_names") == []
    assert q["checkmesh_verdict"] == "ok"


def test_one_region_with_no_verdict_makes_the_key_absent_rather_than_empty(case):  # noqa: F811
    """THE GUARD. An earlier version of this change published `[]` here, and `_LINE_METRICS` lets
    a reader take `[]` as a clean pass - so a mesh half of which nobody judged would have read
    exactly like a mesh that was judged and passed."""
    q = F.quality_of(case, _report(
        **{FLUID_REGION: {"checkmesh_verdict": "failed", "checkmesh_failed_checks": 1,
                          "checkmesh_errors": [CONCAVE]},
           SOLID_REGION: {"checkmesh_verdict": "", "checkmesh_failed_checks": None,
                          "checkmesh_errors": None}}))
    assert "checkmesh_failed_names" not in q, (
        f"a mesh one region of which printed no verdict published a list: "
        f"{q.get('checkmesh_failed_names')}")
    assert "checkmesh_verdict" not in q


def test_neither_region_judged_is_also_absent(case):  # noqa: F811
    q = F.quality_of(case, _report(
        **{FLUID_REGION: {"checkmesh_verdict": "", "checkmesh_errors": None},
           SOLID_REGION: {"checkmesh_verdict": "", "checkmesh_errors": None}}))
    assert "checkmesh_failed_names" not in q and "checkmesh_verdict" not in q


def test_the_names_survive_into_the_panel_payload(case):  # noqa: F811
    """The second, independent stop. mesh_facts is a closed allowlist: a figure absent from it is
    computed, carried, written to the manifest and still never seen."""
    q = F.quality_of(case, _report(
        **{FLUID_REGION: {"checkmesh_verdict": "failed", "checkmesh_failed_checks": 1,
                          "checkmesh_errors": [TETS]},
           SOLID_REGION: {"checkmesh_verdict": "failed", "checkmesh_failed_checks": 1,
                          "checkmesh_errors": [CONCAVE]}}))
    # `mesh_units` is required: a completed mesh whose unit is unknown cannot be shown at
    # all (contracts/mesh_units.completed_mesh_unit raises), so a payload fixture without
    # it tests nothing about this change.
    payload = MF.quality({"mesh_units": "m", "quality": q})
    assert payload.get("checkmesh_failed_names") == [f"{FLUID_REGION}:{TETS}",
                                                     f"{SOLID_REGION}:{CONCAVE}"], payload
    assert payload.get("checkmesh_verdict") == "failed"


def test_the_payload_keeps_an_empty_list_and_drops_an_absent_one(case):  # noqa: F811
    """The three states have to survive the payload too, or the guard above buys nothing."""
    clean = MF.quality({"mesh_units": "m",
                        "quality": {"checkmesh_failed_names": [],
                                    "checkmesh_verdict": "ok"}})
    assert clean["checkmesh_failed_names"] == [] and clean["checkmesh_verdict"] == "ok"
    unjudged = MF.quality({"mesh_units": "m", "quality": {}})
    assert "checkmesh_failed_names" not in unjudged
    assert "checkmesh_verdict" not in unjudged


def test_the_mesh_wide_list_is_not_published_under_the_count_s_name(case):  # noqa: F811
    """`checkmesh_failed_checks` is the COUNT on a region dict and the LIST to foam_exec - a
    collision conjugate.py:1581-1594 records as having already misled a reader. The mesh-wide list
    must not take that spelling."""
    q = F.quality_of(case, _report(
        **{FLUID_REGION: {"checkmesh_verdict": "failed", "checkmesh_failed_checks": 1,
                          "checkmesh_errors": [TETS]},
           SOLID_REGION: {"checkmesh_verdict": "failed", "checkmesh_failed_checks": 1,
                          "checkmesh_errors": [CONCAVE]}}))
    assert not isinstance(q.get("checkmesh_failed_checks"), list), (
        "the mesh-wide list took the name that already means a count")
