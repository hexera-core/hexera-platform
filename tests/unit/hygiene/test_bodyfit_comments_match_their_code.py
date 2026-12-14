# Responsibility: Keep the bodyfit engine's comments from asserting things the code under them
# refutes.
# Boundaries: reads the package's source text; imports none of it, runs no mesher, starts nothing.
"""A COMMENT THAT IS WRONG IS WORSE THAN NO COMMENT, because it is read as evidence.

Three of this package's comments were wrong at once, each in a way that cost a reader a wrong
mental model of the chain, and nothing else in this suite can see a comment at all. Found by
reading every block comment in the package against the code immediately below it, 2026-12-10.
"""
from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).parents[3]
SRC = REPO / "src" / "meshpipeline"


def test_the_bodyfit_engine_states_nothing_its_own_code_refutes():
    """Three comments in this package asserted things the code under them refutes.

    A TEXT TEST AND NOT A BEHAVIOUR TEST, on purpose. Each of these cost a reader a wrong
    mental model of the chain, and nothing else in the suite can see a comment:

      - `runner` priced the decomposed copy against a figure nothing in the path produces, where
        the VM's disk is `gce_vm.disk_gb_for(workspace_gib)` - 4x plus 50 GB on a 200 GB floor,
        off the plan's own figure.
      - `dicts` said the only safe surface count in `refinementSurfaces` is one, which `snappy`
        writes one entry per `zoned` pair against; said `splitMeshRegions` runs after the merge,
        which `native._parallelise` runs under mpirun before it; and called a thinner layer
        stack untried eleven lines above the table that tried it.
      - `review_aids` said this chain has no stage with an mpirun in front of it, where
        `native.stages` ends in `_parallelise`.

    AND FIVE MORE IN `review_aids` WITH THE DIRECT SLAB EXPORT, 2026-12-13, each refuted by the
    deployed binary (bd444ec2fa19) or by the code the comment names:

      - it said `fvSchemes`/`fvSolution` are not needed by the cellSet route, so nothing in it
        depends on `runner._lift_region_dicts`. topoSet does not need them; the EXPORT exits 1
        with `cannot find file ".../system/fluid/fvSchemes"` without them, so the route depends on
        exactly that helper.
      - it said a `-cellSet` export writes the set's boundary and the slab's two cut faces arrive
        as `oldInternalFaces`. They do not arrive at all: the export writes the REGION's own
        patches truncated to the subset, `boundary.vtm` listing `domain_box` and `fluid_to_solid`
        and nothing else.
      - it said the deliverable's `must_contain` is what would carry the cellSet's labelList home.
        `must_contain` is four specific polyMesh files and `bundled_delivery` uses it only to
        refuse a hollow archive; what carries the file is `members`' `M("constant", kind="dir")`
        and `tarfile.add`'s recursion.
      - it explained `-noFaceZones` as meaningful where this binary answers
        `Ignoring [v1806] '-noFaceZones' option`.
      - it priced a slab's cells with a premium of 1.039 that the same probe case did not
        reproduce (73.69 against 68.99 B a cell, 1.068).

    THE SENTINELS ARE THE CLAIMS AND NOT THE BARE FIGURES, deliberately. This repo's comments
    quote the number they are refuting ("The 2,156,011x this note used to quote", dicts.py), so
    a sentinel of "257 GB" would fail an honest correction that says what it corrected.
    """
    bf = SRC / "engines" / "bodyfit"
    refuted = {
        "runner.py": ("picked has 257 GB",),
        "dicts.py": ("ONE surface in `refinementSurfaces`, not two",
                     "split runs after the mesh is back together on one core",
                     "the one lever that has not been tried"),
        "review_aids.py": ("chain runs every stage serially",
                           "`fvSchemes`/`fvSolution` are NOT needed for this",
                           "SET's boundary, not the region's",
                           "`must_contain` is a two-star pattern over the region",
                           "-noFaceZones  this chain tags cell zones",
                           "72.75 x 1.039 = 75.6"),
    }
    found = [f"{name}: {claim!r}"
             for name, claims in refuted.items()
             for claim in claims
             if claim in (bf / name).read_text(encoding="utf-8")]
    assert not found, ("a bodyfit comment states something the code under it refutes: "
                       + "; ".join(found))


def test_the_mandatory_key_comment_sits_above_the_function_it_describes():
    """AND THE MANDATORY-KEY COMMENT DOCUMENTS THE FUNCTION IT DESCRIBES. It drifted two
    constants above `_add_layers_controls` when FINAL_LAYER_FRACTION and MIN_LAYER_FRACTION were
    inserted, so "every key OpenFOAM 2412 demands of addLayersControls" introduced a single
    float."""
    lines = (SRC / "engines" / "bodyfit" / "dicts.py").read_text(
        encoding="utf-8").splitlines()
    i = next(k for k, ln in enumerate(lines) if "ONE COPY, read by both" in ln)
    under = next(ln for ln in lines[i + 1:] if ln.strip() and not ln.lstrip().startswith("#"))
    assert under.startswith("def _add_layers_controls"), (
        "the addLayersControls mandatory-key comment sits above " + under.strip()
        + ", not above the function that writes those keys")
