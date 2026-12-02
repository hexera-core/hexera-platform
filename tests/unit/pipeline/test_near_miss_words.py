# Responsibility: Verify that a sound mesh sent on by a requirement near miss is said with that near miss's own words (the aircraft of 30 Nov ended attempt 1 on CFDREQ-46's thin-parts caveat and read "the far-field domain came out short of the size you asked for").
# Boundaries: pipeline/engine_fallback.classify over plain state; no mesher runs.
from __future__ import annotations

from meshpipeline.pipeline import engine_fallback as EF


def test_a_thin_parts_near_miss_is_said_as_itself():
    thin = {"kind": "thin_parts_short", "gate": "cad_fidelity",
            "words": "the mesh does not follow the thin parts of your CAD, and their finer cells were held back"}
    f = EF.classify({"executor_success": True, "requirement_caveats": [thin]})
    assert f is not None and "thin parts" in f.reason and "far-field" not in f.reason


def test_a_domain_near_miss_keeps_its_words():
    f = EF.classify({"executor_success": True, "requirement_caveats": [{"gate": "domain_extent"}]})
    assert f is not None and "far-field domain came out short" in f.reason
