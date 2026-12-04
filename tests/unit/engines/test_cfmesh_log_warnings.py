# Responsibility: Pin LAD-cfd-34 - cfMesh's own warnings while it builds are counted and told in plain words.
from __future__ import annotations

from meshpipeline.contracts.narration import plain
from meshpipeline.engines.cfmesh import log_warnings as W
from meshpipeline.engines.cfmesh import native as N

# lines cartesianMesh printed on the lab's notchback and car with wheels (4 Dec 2026)
_LOG = """--> FOAM Warning :
    From bool Foam::Module::edgeExtractor::checkFacePatchesGeometry()
    Found 34 points with inverted surface normals. Getting rid of them...
--> FOAM Warning :
    From bool Foam::Module::polyMeshGenChecks::checkFacePyramids(...)
    Error in face pyramids: 9 faces pointing the wrong way!
--> FOAM Warning :
    89 faces with severe warpage(flatness < 0.8) found.
    200 zero or negative part tetrahedra detected.
Iteration 0. Number of bad faces is 235
    Error in face pyramids: 2 faces pointing the wrong way!
    43 zero or negative part tetrahedra detected.
--> FOAM Warning :
    From void Foam::Module::refineBoundaryLayers::setNumberOfLayersForPatch(const Foam::word&, Foam::label)
    The specified number of boundary layers for patch body_0 is less than 2... boundary layers disabled for this patch!
    Large face skewness detected.  Max skewness = 6.37085 Average skewness = 0.0894177.
This may impair the quality of the result.
291 highly skew faces detected.
"""


def test_each_kind_is_counted_and_the_in_build_checks_by_their_last_count():
    got = W.count(_LOG)
    assert got["layers_not_split"] == ["body_0"]
    assert got["inverted_surface_points"] == 34
    assert got["wrong_way_faces"] == 2 and got["collapsed_cell_parts"] == 43       # the last round, not the first
    assert got["warped_faces"] == 89 and got["skewed_faces"] == 291
    assert W.count("Iteration 0. Number of bad faces is 0\nEnd\n") == {}


def test_they_are_told_in_plain_words_never_as_a_verdict():
    lines = W.told(W.count(_LOG))
    assert lines[0] == ("One wall layer was asked, so the mesher kept its single wall layer on 1 wall surface as "
                        "built: it splits that layer only when 2 or more are asked.")
    assert lines[1] == ("While building, the mesher found and worked on 34 surface points facing the wrong way, "
                        "2 faces pointing the wrong way, 43 collapsed cell pieces, 89 badly warped faces and "
                        "291 badly skewed faces; the finished mesh was checked after that.")
    assert all(plain(x) == x for x in lines)                         # the leak guard: no tool or code name


def test_the_counts_and_lines_ride_with_the_quality_record(tmp_path):
    (tmp_path / "cartesianMesh.log").write_text(_LOG)
    q = N._with_told(tmp_path, {"cells": 1000}, None)
    assert q["cfmesh_warnings"]["rule"] == "LAD-cfd-34" and q["cfmesh_warnings"]["wrong_way_faces"] == 2
    assert len(q["told"]) == 2
