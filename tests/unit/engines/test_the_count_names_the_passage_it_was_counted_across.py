# Responsibility: Verify a two-scale conjugate plan reports its narrowest passage as the narrowest and the passage `cells_across` was counted across as that, and that both travel to the customer.
# Boundaries: the plan's two width fields and the two consumers finalize has for them. How the two
# scales are CHOSEN belongs to test_a_two_scale_part_is_sized_at_two_cell_sizes.py.
#
# THE RUN THIS FILE EXISTS FOR. Job 79e1a3e4-c6d2-4aa6-b6e5-bd9403126d4a, the real Corintis cold
# plate, 2026-12-16. Its own conjugate_plan.json says both of these, in the same file:
#
#   "sizing_basis": "...meshed at a FORCED thin cell of 25.1578 um (3.91 across this part's
#                    98.2422 um passages), with 0.2013 mm over the 2.11 mm ones (10.50 across)..."
#   "narrowest_m":  0.002112337225        <- 2112.337 um, which is the BROAD passage
#
# and its delivered verdict told the customer "the plan asked for 10 cells across the narrowest
# passage (2112 um wide)". 98.2422 um is the narrowest; 2112 um is 21.5x wider. `driver.py` set
# `narrowest = float(scales["broad"]["width_m"])` so that `background_for(narrowest, cells_across,
# levels)` would reproduce the planner's background, and nothing renamed the field - but the
# background has been passed to `plan_for` explicitly since the pinned-cell work, so the pairing
# that line existed for was already gone and all it still did was mislabel the passage.
#
# `spec.py` had already written the finding down without acting on it: "The same plan file also
# records cells_across 10 against a narrowest_m of 2112 um, so two numbers called 'cells across'
# were measured against two different passages in one run."
from __future__ import annotations

from pathlib import Path

import pytest

from meshpipeline.engines.cfmesh_conjugate import finalize as F
from meshpipeline.engines.cfmesh_conjugate import native as N
from meshpipeline.engines.cfmesh_conjugate import plan as PL
from meshpipeline.engines.passage import PASSAGE_CELLS_ACROSS

#: job 79e1a3e4's own figures: the thin passages, the broad ones, and the background it meshed at
NARROWEST_M = 9.82422e-05
BROAD_M = 0.002112337225
BACKGROUND_M = 0.0004025248
CELLS_ACROSS = 10

LO = (-0.06157654, 0.02011018, -0.008590401)
HI = (0.1159235, 0.06194618, 0.0924096)


def _plan_for(**kw):
    """`driver.drive`'s own call, with this job's numbers."""
    args = {"narrowest_m": NARROWEST_M, "fluid_volume_m3": 5.3661786893e-05, "passages": 2,
            "solid_lo": LO, "solid_hi": HI, "fluid_lo": LO, "fluid_hi": HI,
            "cells_across": CELLS_ACROSS, "levels": 1, "background_m": BACKGROUND_M,
            "cells_across_passage_m": BROAD_M, "no_ports": True}
    args.update(kw)
    return PL.plan_for(**args)[0]


# ---- the plan holds two widths, under names that say which is which ---------------------------

def test_the_narrowest_passage_is_the_narrowest_passage():
    plan = _plan_for()
    assert plan.narrowest_m == pytest.approx(NARROWEST_M)
    assert plan.cells_across_passage_m == pytest.approx(BROAD_M)
    assert plan.cells_across == CELLS_ACROSS
    assert plan.cells_across_passage_m / plan.narrowest_m == pytest.approx(21.5, abs=0.1), (
        "the two passages this job was sized on differ by 21.5x; if they are ever the same number "
        "again, one of them has been overwritten by the other")


def test_a_single_scale_part_counts_across_its_narrowest_and_says_so():
    """Every part in the corpus but this one. The caller says nothing and the two are one number,
    so no reader has to learn a second field to get the old answer."""
    plan = _plan_for(cells_across_passage_m=0.0, background_m=None)
    assert plan.cells_across_passage_m == pytest.approx(plan.narrowest_m)


def test_the_cell_size_is_untouched_by_the_rename():
    """THE RISK IN THIS CHANGE, CHECKED. `narrowest_m` used to carry the broad width because
    `background_for(narrowest_m, cells_across, levels)` had to reproduce the planner's background.
    It no longer derives anything on this path - the caller passes `background_m` - so the cell the
    mesher is handed must be bit-identical to the one job 79e1a3e4 was actually built at."""
    assert _plan_for().background_cell_m == pytest.approx(BACKGROUND_M, abs=0.0)
    # and where the caller has no background, the NARROWEST is still what one is derived from
    derived = _plan_for(cells_across_passage_m=0.0, background_m=None)
    assert derived.background_cell_m == pytest.approx(
        PL.background_for(NARROWEST_M, CELLS_ACROSS, 1))


def test_the_pair_survives_the_plan_on_disk(tmp_path):
    PL.write_plan(tmp_path, _plan_for())
    back = PL.read_plan(tmp_path)
    assert back.narrowest_m == pytest.approx(NARROWEST_M)
    assert back.cells_across_passage_m == pytest.approx(BROAD_M)


# ---- and crosses the container boundary -------------------------------------------------------

def test_the_pair_crosses_the_container_boundary():
    """`native._as_dict` decides what finalize can read on the far side, and it is the hop that
    dropped `outer_patch` for the same reason. A key missing here is a sentence that falls back to
    calling the broad passage the narrowest."""
    from meshpipeline.engines.cfmesh_conjugate.conjugate import (
        FLUID_REGION,
        SOLID_REGION,
        ConjugateReport,
        RegionReport,
    )

    rep = ConjugateReport(
        fluid=RegionReport(name=FLUID_REGION, cells=102536327, volume_m3=5.3e-5, mesh_ok=True),
        solid=RegionReport(name=SOLID_REGION, cells=176745459, volume_m3=2.2e-4, mesh_ok=True),
        interface_faces_fluid=16582198, interface_faces_solid=16582198)
    body = N._as_dict(rep, _plan_for())
    assert body["plan"]["narrowest_m"] == pytest.approx(NARROWEST_M)
    assert body["plan"]["cells_across_passage_m"] == pytest.approx(BROAD_M)


# ---- the two consumers ------------------------------------------------------------------------

#: the plan block as `native._as_dict` writes it for this job, once the pair exists
JOB_PLAN = {"background_cell_m": BACKGROUND_M, "levels": 1, "cells_across": CELLS_ACROSS,
            "volume_tol": 0.05, "narrowest_m": NARROWEST_M,
            "cells_across_passage_m": BROAD_M, "expect_fluid_pieces": 2}

#: ...and as job 79e1a3e4's own conjugate_report.json really carries it: no pair, and the one
#: width it has is the broad passage under the narrow name
HEAD_PLAN = {"background_cell_m": BACKGROUND_M, "levels": 1, "cells_across": CELLS_ACROSS,
             "volume_tol": 0.05, "narrowest_m": BROAD_M, "expect_fluid_pieces": 2}


def _quality(tmp_path, plan=None):
    return F.quality_of(Path(tmp_path), {"plan": dict(plan or JOB_PLAN), "regions": {}})


def test_consumer_one_the_manifest_publishes_both_widths(tmp_path):
    """`quality.narrowest_passage_m` is the only structured record of this measurement anywhere -
    job 79e1a3e4's workspace holds the real figure in no field at all, only inside the
    `sizing_basis` sentence - and it was publishing the broad passage."""
    q = _quality(tmp_path)
    assert q["narrowest_passage_m"] == pytest.approx(NARROWEST_M)
    assert q["cells_across_passage_m"] == pytest.approx(BROAD_M)
    assert q["cells_across_asked"] == CELLS_ACROSS


def test_consumer_two_the_sentence_names_the_passage_the_count_belongs_to(tmp_path):
    """THE SENTENCE THE CUSTOMER READ. It went into job 79e1a3e4's verdict as "10 cells across the
    narrowest passage (2112 um wide)" - the count is right, the width is right, and the word
    joining them was wrong."""
    said = F._resolution_short(JOB_PLAN)
    assert said and len(said) == 1
    line = said[0]
    assert "2112 um wide" in line, "the width the count belongs to is still named"
    assert "98.24 um" in line, "and so is the passage that really is the narrowest"
    assert "BROAD" in line
    assert str(PASSAGE_CELLS_ACROSS) in line


def test_a_single_scale_part_gets_no_second_clause():
    """One passage, one count, one width - and the sentence stays the sentence it was."""
    said = F._resolution_short({"cells_across": 5, "narrowest_m": NARROWEST_M,
                                "cells_across_passage_m": NARROWEST_M})
    assert said and "BROAD" not in said[0]
    assert "98.24 um wide" in said[0]


def test_a_plan_written_before_the_pair_existed_still_reads(tmp_path):
    """JOB 79e1a3e4'S OWN MANIFEST, which has no `cells_across_passage_m` key and a `narrowest_m`
    of 2112 um. It keeps saying 2112 um, because that is the only number in it - the point of the
    pair is that no FUTURE run is told the same thing, not that an old artifact can be re-read into
    a measurement it never carried."""
    said = F._resolution_short(HEAD_PLAN)
    assert said and "2112 um wide" in said[0] and "BROAD" not in said[0]
    q = _quality(tmp_path, HEAD_PLAN)
    assert q["narrowest_passage_m"] == pytest.approx(BROAD_M)
    assert q["cells_across_passage_m"] == pytest.approx(BROAD_M), (
        "an absent pair reads as one passage, never as 0.0 - a zero width would make every reader "
        "of this key divide by nothing")


# ---- and the driver really passes it ------------------------------------------------------------

def _driver_source() -> str:
    from meshpipeline.engines.cfmesh_conjugate import driver

    return Path(driver.__file__).read_text(encoding="utf-8")


def test_the_driver_no_longer_overwrites_the_narrowest_passage():
    """Asserted on the source for the reason test_the_two_scale_plan_reaches_the_mesher.py gives:
    building the two-scale branch for real means an async run with a workspace, a mesher and a
    model behind it. The tests above are the chain from `plan_for` onward; this is the one
    assignment above it."""
    src = _driver_source()
    assert 'narrowest = float(scales["broad"]["width_m"])' not in src, (
        "the driver is overwriting the part's narrowest passage with its broad one again, and "
        "every reader downstream calls the result the narrowest")
    assert 'across_passage_m = float(scales["broad"]["width_m"])' in src
    assert src.count("cells_across_passage_m=across_passage_m") == 2, (
        "the width reaches only one of the two plan_for calls (the second is the no-ports path), "
        "so a part whose ports cannot be named is still mislabelled")
    assert 'narrowest = float(rec["narrowest_m"])' in src, (
        "the narrowest passage no longer comes from the extraction's own measurement")
