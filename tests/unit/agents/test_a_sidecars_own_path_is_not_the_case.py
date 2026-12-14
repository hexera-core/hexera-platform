# Responsibility: Verify the rerun guard's case digest ignores bookkeeping written beside the
# surfaces, so two attempts of one case match and the second is refused before a mesher starts.
"""The guard that stops an identical re-run could not fire, and a sidecar's own path is why.

MEASURED on job be3689c1, the real Corintis plate, 2026-12-14, off the two attempt workspaces the
run left on disk. Every file that IS the case was identical between attempt 1 and attempt 2 -
`bodyfit_plan.json` md5 3a667ae98fbf68e36b6145ebe706b12e at 3,535 B both times, and `domain.stl`,
`fluid.stl`, `fluid_fine.stl`, `geometry.step` and `input.stl` all sha256-identical. The digests
were not: e21454143303 against 355e94775fb6. The difference was two JSON records the coolant read
leaves in `constant/triSurface/fluid_fluid_volume/`, which name the files they describe by
ABSOLUTE PATH - so one says `.../generation_1/attempt_1/constant/triSurface/fluid.stl` and the
other says `.../attempt_2/...`. The attempt's own directory name was in the digest, so no two
attempts of one case could ever match.

What that cost: attempt 2 launched a second n2-highmem-32 on a byte-identical plan and would have
been refused by the identical gate, and attempts 3 to 5 were queued behind it. The comment under
`before_launch` already records the same loss measured on 2026-11-12 - "80 minutes and two
n2-highmem-32 hours of work that could not have come out differently" - so this is the second time
it has been paid for, both times because the guard written to prevent it could not fire.

With the fix the same two workspaces digest to 67014ff03b88ddd2afc1 on both sides.
"""
from __future__ import annotations

import json

from meshpipeline.agents.builder import rerun_guard as rg

#: The shape the coolant read leaves beside the surfaces (cad/fluid_volume writes these).
SIDECAR_DIR = "fluid_fluid_volume"
REQUIRED = ("bodyfit_plan.json", "constant/triSurface/fluid.stl")


def _attempt(root, name: str, *, plan: bytes = b'{"cells": 69704256}',
             stl: bytes = b"solid f\nendsolid f\n") -> object:
    """One attempt workspace holding an identical case, plus sidecars naming their own paths."""
    ws = root / name
    (ws / "constant" / "triSurface" / SIDECAR_DIR).mkdir(parents=True)
    (ws / "bodyfit_plan.json").write_bytes(plan)
    surf = ws / "constant" / "triSurface"
    (surf / "fluid.stl").write_bytes(stl)
    (surf / "domain.stl").write_bytes(b"solid d\nendsolid d\n")
    # the two records, byte-different between attempts for no reason the mesher can see
    (surf / SIDECAR_DIR / "fluid_volume_task.json").write_text(json.dumps(
        {"source": str(ws / "geometry.step"), "out_path": str(surf / "fluid.stl"),
         "domain_path": str(surf / "domain.stl")}, indent=1))
    (surf / SIDECAR_DIR / "fluid_volume_answer.json").write_text(json.dumps(
        {"path": str(surf / "domain.stl"), "seconds": 99.8 if name.endswith("1") else 159.0},
        indent=1))
    return ws


def test_two_attempts_of_one_case_digest_the_same_though_their_sidecars_do_not(tmp_path):
    """THE DEFECT, in the shape the real run had it."""
    a1 = _attempt(tmp_path, "attempt_1")
    a2 = _attempt(tmp_path, "attempt_2")

    # the sidecars really do differ, which is the premise - if they did not, this test proves nothing
    s1 = (a1 / "constant" / "triSurface" / SIDECAR_DIR / "fluid_volume_task.json").read_bytes()
    s2 = (a2 / "constant" / "triSurface" / SIDECAR_DIR / "fluid_volume_task.json").read_bytes()
    assert s1 != s2, "the fixture must reproduce sidecars that differ, or there is nothing to ignore"

    # and every file that IS the case is identical
    assert (a1 / "bodyfit_plan.json").read_bytes() == (a2 / "bodyfit_plan.json").read_bytes()
    assert ((a1 / "constant/triSurface/fluid.stl").read_bytes()
            == (a2 / "constant/triSurface/fluid.stl").read_bytes())

    d1, d2 = rg.case_digest(a1, REQUIRED), rg.case_digest(a2, REQUIRED)
    assert d1 == d2, (
        "two attempts that hand the mesher a byte-identical case must digest the same, or the "
        f"rerun guard can never refuse the second: {d1[:16]} against {d2[:16]}")


def test_the_digest_still_covers_every_surface_staged_for_the_mesher(tmp_path):
    """THE CONTROL that stops the fix becoming 'ignore the surface directory'. A different SURFACE
    is a different case and must still change the digest - this is the half a suffix filter could
    quietly break."""
    a1 = _attempt(tmp_path, "attempt_1")
    a2 = _attempt(tmp_path, "attempt_2")
    (a2 / "constant" / "triSurface" / "domain.stl").write_bytes(b"solid OTHER\nendsolid OTHER\n")

    assert rg.case_digest(a1, REQUIRED) != rg.case_digest(a2, REQUIRED), (
        "a staged surface that changed must change the digest, or the guard would refuse a case "
        "nobody has run")


def test_a_changed_spec_or_a_changed_rung_still_changes_the_digest(tmp_path):
    """The other two halves of the case: the engine's authored spec, and the resolution rung that
    `_FACT_FILES` exists for. Neither lives in the surface directory, so neither is touched by the
    fix - asserted so that a later tidy-up of the file set cannot drop them silently."""
    a1 = _attempt(tmp_path, "attempt_1")
    a2 = _attempt(tmp_path, "attempt_2", plan=b'{"cells": 55000000}')
    assert rg.case_digest(a1, REQUIRED) != rg.case_digest(a2, REQUIRED), "a changed plan is a changed case"

    a3 = _attempt(tmp_path, "attempt_3")
    assert rg.case_digest(a1, REQUIRED) == rg.case_digest(a3, REQUIRED)
    (a3 / "resolution_ladder.json").write_text(json.dumps({"rung": 2}))
    assert rg.case_digest(a1, REQUIRED) != rg.case_digest(a3, REQUIRED), (
        "a retry one rung up hands the mesher a different case even with the same spec (LAD-cfd-1)")
