# Responsibility: The number of separate pieces each delivered region came out in is read off its own checkMesh log, reported as evidence, and never passed over in silence.
# Owns: native.mesh_pieces, gates.gate_mesh_pieces and PIECE_COUNT_UNJUDGED, gate_chain._piece_lines, and the two published GateSpec claims those gates feed.
# Boundaries: log text and manifests in, verdicts and published strings out. No OpenFOAM runs here, and the quoted lines are the verdict lines of job 743e489f's own checkMesh reports, not its geometry.
"""A COOLANT DELIVERED IN THREE PIECES AND NOT ONE GATE SAID A WORD.

MEASURED, job 743e489f-fd5e-494f-91d7-6e78ec0a1ecb, 2026-12-14, the real Corintis cold plate -
the run that delivered 69,313,632 cells in two regions with `rc 0` and `mesh_ok True`:

    log.checkMesh.fluid:62   *Number of regions: 3
    log.checkMesh.fluid:63    The mesh has multiple regions which are not connected by any face.
    log.checkMesh.fluid:105  Mesh OK.
    log.checkMesh.solid:68   *Number of regions: 2        ... :110  Mesh OK.
    log.split:44             Number of regions:2

One asterisk and no `Failed N mesh checks`, so `gate_check_mesh` PASSES both regions;
`gate_regions` passes because both NAMED regions exist; `gate_split` passes because the SPLIT
produced the two cellZones asked of it. The count did reach the manifest - inside the prose of
`checkmesh_why`, as one of five evidence lines - where nothing parses it, and where it survives
only because the piece count happens to be among the first five lines that gate keeps.

AND IT IS NOT SIMPLY A DEFECT, which is why the verdict here is "reported and not judged" and not
a refusal. Three readings of this same part, all on the record:

  - THE CAD'S COOLANT IS IN TWO PIECES. On our own watertight extraction, within 0.046% of the
    CAD's declared volume: plate channels 52,140.3 mm3 and an 8 mm outlet bore 1,496.8 mm3,
    separated by a flat 0.500 mm of metal that belongs to the assembly. `Inlet` opens on the
    first, `Outlet` on the second.
  - A FLUID PIECE COUNT IS ALSO WHAT A REAL DEFECT LOOKS LIKE. A 283M-cell run was refused on 6
    fluid pieces and 4 of them were 247.998 mm3 of METAL mislabelled as fluid - background cells
    3.3 to 3.9 mm deep in the metal, winding number 0.0000 against both shells.
  - A FACE-DISCONNECTED SOLID IS A PINCH. Measured on this part, each island shares exactly 36
    POINTS and zero faces with the main body (59 pieces at 8-across, 5 at 2-across). checkMesh
    counts regions by FACE connectivity, so it calls a pinch a separate region - and the metal is
    one body. A gate that failed on that would refuse the customer's own part.

So the count is evidence on every run and the comparison it would need - the geometry scout's "2
passages" for this part - is not reachable from a gate: `flow_topology` is `""` in that job's
manifest, `quality` carries no passage count, and `cad/fluid_passages.staged_passage_count` reads
a `passages_read.json` this route never writes. `gates.gate_mesh_pieces` says that in words
instead of inventing a bar, and these tests hold it to both halves: it reports the count and the
size of every piece, and it never refuses.

WHAT THE PER-PIECE CELL COUNTS SAY, and the reason they are read and not just the count: the
fluid's three pieces are 35,244,229 + 9,159 + 1 cells, which sum to its own `cells: 35253389`
exactly. The 9,159 are coarse background cells (the plan's background cell is 483.654 x 845.429 x
399.999 um = 1.6356e-10 m3, which is also the `Max volume 1.63557501397e-10` of that same report),
so that piece is 1,498.0 mm3 against the CAD's 1,496.8 mm3 outlet bore - 0.08% apart, i.e. it IS
the second passage. The third piece is a SINGLE cell.
"""
from __future__ import annotations

import json

from meshpipeline.engines.bodyfit import gate_chain, gates, native
from meshpipeline.engines.gates import GateCtx

# ---------------------------------------------- job 743e489f's own checkMesh verdict lines -----
#: `log.checkMesh.fluid`, the lines that carry a verdict: the stats block, the topology block with
#: the piece count and the sizes checkMesh writes under it, and the final line. Copied from that
#: job's workspace; the rest of its 108 lines is patch and geometry detail.
REAL_FLUID = """Create polyMesh for time = constant

Time = constant

Mesh stats fluid
    points:           39825848
    faces:            110204682
    internal faces:   101321315
    cells:            35253389

Checking topology...
    Boundary definition OK.
    Point usage OK.
    Face vertices OK.
   *Number of regions: 3
    The mesh has multiple regions which are not connected by any face.
  <<Writing region information to "constant/cellToRegion"
  <<Writing region 0 with 35244229 cells to cellSet region0
  <<Writing region 1 with 9159 cells to cellSet region1
  <<Writing region 2 with 1 cells to cellSet region2

Checking geometry...
    Max aspect ratio = 106.813554849 OK.
    Min volume = 3.77853682502e-13. Max volume = 1.63557501397e-10.  Cell volumes OK.
    Max skewness = 3 OK.

Mesh OK.

End
"""

#: `log.checkMesh.solid` of the same job: two pieces, the smaller 260 cells - the PINCH.
REAL_SOLID = """Mesh stats solid
    cells:            34060243

Checking topology...
   *Number of regions: 2
    The mesh has multiple regions which are not connected by any face.
  <<Writing region information to "constant/cellToRegion"
  <<Writing region 0 with 34059983 cells to cellSet region0
  <<Writing region 1 with 260 cells to cellSet region1

Mesh OK.
"""

#: What checkMesh prints for a region that is ONE body: no asterisk, no cellSets, an `(OK)`.
ONE_PIECE = """Mesh stats fluid
    cells:            8232

Checking topology...
    Number of regions: 1 (OK).

Mesh OK.
"""


def _ws(tmp_path, rows, **logs):
    """A workspace with the manifest rows `finalize` writes and whichever checkMesh logs exist."""
    (tmp_path / "mesh_manifest.json").write_text(
        json.dumps({"quality": {"regions": rows}}), encoding="utf-8")
    for name, text in logs.items():
        (tmp_path / f"log.checkMesh.{name}").write_text(text, encoding="utf-8")
    return GateCtx(workspace=tmp_path, engine="bodyfit")


_PASSED = [{"name": "fluid", "type": "fluid", "checkmesh_verdict": "passed"},
           {"name": "solid", "type": "solid", "checkmesh_verdict": "passed"}]


# ------------------------------------------------------------------------ reading the count ----
def test_the_delivered_plates_own_logs_read_as_three_pieces_and_two():
    """Every figure here is job 743e489f's. The sum is the evidence this reader saw all of them."""
    fluid = native.mesh_pieces(REAL_FLUID)
    assert fluid["pieces"] == 3
    assert fluid["cells"] == [35_244_229, 9_159, 1]
    assert fluid["cells_sum"] == fluid["region_cells"] == 35_253_389, (
        "the pieces have to account for the region's own cell count exactly")
    solid = native.mesh_pieces(REAL_SOLID)
    assert solid["pieces"] == 2 and solid["cells"] == [34_059_983, 260]
    assert solid["cells_sum"] == solid["region_cells"] == 34_060_243


def test_the_count_is_read_where_the_split_readers_pattern_cannot_see_it():
    """THE TWO COUNTS ARE DIFFERENT QUESTIONS AND DIFFERENT SPELLINGS.

    `native._REGIONS` reads log.split's `Number of regions:2` and requires a digit immediately
    after the colon. checkMesh writes `   *Number of regions: 3`, with an asterisk and a space.
    One reader for both would have returned no count here and been read as "nothing to report",
    which is exactly how a coolant in three pieces goes unmentioned.
    """
    assert native._REGIONS.search(REAL_FLUID) is None, (
        "if the split's pattern now matches a checkMesh log, this test is the wrong guard")
    assert native.mesh_pieces(REAL_FLUID)["pieces"] == 3
    # and the reader that owns log.split still reads log.split
    assert native.split_verdict("Number of regions:2\n")["regions"] == 2


def test_a_log_with_no_count_in_it_says_so_instead_of_answering_one():
    v = native.mesh_pieces("Mesh stats fluid\n    cells: 10\n\nMesh OK.\n")
    assert v["pieces"] is None and v["cells"] == []
    assert "no 'Number of regions:' line" in v["why"]


def test_a_count_without_its_piece_sizes_reports_the_count_and_names_what_is_missing():
    """An older checkMesh, or one that could not write the cellSets, still has a count worth
    reporting - and the gate must not read the absent sizes as zero pieces."""
    v = native.mesh_pieces("    cells: 100\n   *Number of regions: 4\n")
    assert v["pieces"] == 4 and v["cells"] == [] and v["cells_sum"] is None
    assert "with M cells" in v["why"]
    out = gates.gate_mesh_pieces("fluid", v, region_type="fluid")
    assert out.passed is None and "4 separate pieces" in out.why and "with M cells" in out.why


# -------------------------------------------------------------------------------- the rule -----
def test_the_customers_three_fluid_pieces_are_reported_with_every_size_and_not_refused():
    out = gates.gate_mesh_pieces("fluid", native.mesh_pieces(REAL_FLUID), region_type="fluid")
    assert out.passed is None, (
        f"a fluid piece count is not a verdict on this route - see this module's docstring for "
        f"the three readings that say so:\n{out.why}")
    assert "3 separate pieces" in out.why
    for n in ("35,244,229", "9,159", "1 cell"):
        assert n in out.why, f"every piece's size is the evidence, and {n} is missing:\n{out.why}"
    assert "sum to this region's own 35,253,389 cells exactly" in out.why
    assert "smallest of them is 1 cell" in out.why, (
        "a piece of one cell is the fact a reader of this most needs: " + out.why)
    # IT USED TO ASSERT "2 passages", and that was pinning the overclaim rather than the
    # behaviour: this row is reached by a region being typed `fluid`, so a hard-coded count told
    # every future job the scout had read 2 passages off ITS part. What has to be there is that
    # the comparison was not made and why - see
    # `test_no_material_row_states_another_run_as_a_fact_about_this_part`.
    assert "UNJUDGED" in out.why, f"a count with no comparison has to say so:\n{out.why}"
    assert "no passage count here to compare a piece count with" in out.why, (
        f"the count has to say what it is not being compared against:\n{out.why}")
    assert "has not been established here" in out.why, (
        f"and that the two readings it cites point opposite ways:\n{out.why}")


def test_a_pinched_solid_is_reported_as_what_it_is_and_never_failed():
    """The record says this is ONE body: 36 shared points, zero shared faces. A FAIL here would
    refuse the customer's part, and would spend job 743e489f's 8,311.8 s again on a chain that is
    deterministic in this - the rebuild produces the same pinch."""
    out = gates.gate_mesh_pieces("solid", native.mesh_pieces(REAL_SOLID), region_type="solid")
    assert out.passed is not False
    assert out.passed is None and "2 separate pieces" in out.why and "260 cells" in out.why
    assert "PINCH" in out.why and "36 points" in out.why


def test_one_connected_body_is_the_one_answer_this_gate_calls_clean():
    out = gates.gate_mesh_pieces("fluid", native.mesh_pieces(ONE_PIECE), region_type="fluid")
    assert out.passed is True and "one connected body" in out.why


def test_a_region_with_no_log_is_not_judged_and_is_not_failed():
    out = gates.gate_mesh_pieces("fluid", {"pieces": None, "cells": [], "why": "no log"})
    assert out.passed is None and "no log" in out.why


def test_a_material_this_gate_has_no_reading_for_borrows_neither_measurement():
    """A third region - a chip - is neither the coolant nor the plate, and the gate says the
    generic thing rather than quoting a pinch it has not measured on that part."""
    out = gates.gate_mesh_pieces("chip", native.mesh_pieces(REAL_SOLID), region_type="chip")
    assert out.passed is None
    assert "PINCH" not in out.why and "passages" not in out.why
    assert "no measurement of its own for this material" in out.why


# ------------------------------------------------------------- the count reaching the chain ----
def test_the_chain_reads_the_count_for_every_region_and_still_passes_the_delivered_plate(tmp_path):
    """The arm cannot change this gate's answer: job 743e489f passed it and still does."""
    ctx = _ws(tmp_path, _PASSED, fluid=REAL_FLUID, solid=REAL_SOLID)
    lines = gate_chain._piece_lines(ctx, _PASSED)
    assert [ln.split(":")[0] for ln in lines] == ["N/A   pieces fluid", "N/A   pieces solid"]
    assert "3 separate pieces" in lines[0] and "2 separate pieces" in lines[1]
    ok, feedback = gate_chain._gate_checkmesh(ctx)
    assert ok and feedback == "", feedback


def test_a_region_whose_checkmesh_failed_is_refused_WITH_the_piece_counts(tmp_path):
    """The one surface a passing gate cannot publish to: when this gate refuses, the evidence it
    read goes out with the refusal instead of only into the log."""
    rows = [{"name": "fluid", "type": "fluid", "checkmesh_verdict": "failed",
             "checkmesh_why": "Failed 1 mesh checks."},
            {"name": "solid", "type": "solid", "checkmesh_verdict": "passed"}]
    ok, feedback = gate_chain._gate_checkmesh(
        _ws(tmp_path, rows, fluid=REAL_FLUID, solid=REAL_SOLID))
    assert ok is False
    assert "Failed 1 mesh checks." in feedback
    assert "3 separate pieces" in feedback and "260 cells" in feedback, (
        f"the refusal carries what was read about every region:\n{feedback}")


def test_a_workspace_whose_checkmesh_logs_did_not_come_home_is_not_a_refusal(tmp_path):
    """The logs are read where `log.blockMesh` is read from, and a delivery measured after the
    fact can have neither. `_gate_checkmesh` re-reads the mesher's verdict for exactly this
    reason, and the piece arm must not undo it."""
    ctx = _ws(tmp_path, _PASSED)
    lines = gate_chain._piece_lines(ctx, _PASSED)
    assert all(ln.startswith("N/A ") and "is not in the workspace" in ln for ln in lines), lines
    ok, feedback = gate_chain._gate_checkmesh(ctx)
    assert ok and feedback == "", feedback


# ----------------------------------------------- what the customer is actually shown ------------
def test_the_published_checkmesh_claim_does_not_read_as_one_connected_body():
    """`pipeline/executor.py` publishes `GateSpec.proves` with a tick for a gate that passed and
    discards its feedback, so this sentence is the whole of what the customer is told about the
    mesh checker. On a coolant in three pieces, "OpenFOAM's own mesh checker passed every
    delivered region" is true and is read as more than it says."""
    spec = next(g for g in gate_chain.BODYFIT_GATES if g.key == "checkmesh")
    assert "not a count of how many separate pieces" in spec.proves, (
        f"the published claim has to stop short of connectivity: {spec.proves!r}")


def test_no_material_row_states_another_run_as_a_fact_about_this_part():
    """THESE ROWS ARE KEYED ON A MATERIAL, NOT ON A PART, so every sentence in one is published
    about a part it was not measured on.

    The first version read "this customer's coolant is in two pieces in the CAD" and "measured on
    this part, each island shares exactly 36 points and ZERO faces with the main body". A region
    reaches its row by being typed `fluid` or `solid` and nothing else, so any future job was told
    those as facts about ITS part. The 36-points / 59-pieces reading is not even this route's:
    `cfmesh_conjugate/conjugate.py:2091,2095` measured it on the STAIRCASE route at 8-across and
    2-across, and nothing has measured a body-fitted run's islands at all.

    AND THE SOLID ROW PUBLISHED THE VERDICT ITS OWN GATE SAYS IT IS NOT REACHING: it ended "so the
    metal is one body and this count is not a defect", inside a sentence prefixed UNJUDGED.
    """
    from meshpipeline.engines.bodyfit import gates

    rows = dict(gates.PIECE_COUNT_UNJUDGED)
    assert set(rows) == {"fluid", "solid"}, rows.keys()
    for material, text in rows.items():
        assert "this customer" not in text, (
            f"{material}: this row is reached by material, not by part: {text!r}")
        assert "measured on this part" not in text, (
            f"{material}: it was measured on another run: {text!r}")

    solid = rows["solid"]
    assert "is not a defect" not in solid, (
        f"an UNJUDGED sentence may not publish the verdict: {solid!r}")
    assert "reported and not judged" in solid, (
        f"it has to say it reached no verdict: {solid!r}")
    assert "staircase" in solid, (
        f"the one measurement it cites is another route's and has to say so: {solid!r}")

    fluid = rows["fluid"]
    assert "has not been established here" in fluid, (
        f"two readings point opposite ways and this row has to say which it is not: {fluid!r}")


def test_the_smallest_piece_is_said_even_when_the_regions_own_total_is_unreadable():
    """THE ONE FACT THAT TELLS A STRAY CELL FROM A SECOND PASSAGE, and it used to be nested under
    an unrelated condition.

    The clause sat inside the `region_cells` branch - the one that checks the pieces sum to the
    region's own `cells:` line - so a reading whose total could not be read reported the sizes and
    then dropped the smallest. checkMesh does print `cells:` in practice, which is why no test
    caught it; the condition was still the wrong one, because what makes the smallest piece worth
    saying has nothing to do with whether the total parsed.
    """
    from meshpipeline.engines.bodyfit import gates

    out = gates.gate_mesh_pieces("fluid", {"pieces": 3, "region_cells": None,
                                           "cells": [35_244_229, 9_159, 1]},
                                 region_type="fluid")
    assert out.passed is None, out.why
    assert "smallest of them is 1 cell" in out.why, (
        "a piece of one cell is the fact a reader most needs, whether or not the region's own "
        f"total could be read: {out.why!r}")
    assert "sum to" not in out.why, (
        f"there is no total to sum against here: {out.why!r}")
