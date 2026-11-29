# Responsibility: Verify the two render paths that feed the viewer's quality panel never publish a
# figure nobody measured, and never let an empty hotspot list stand for a mesh that passed.
"""A bar with no measurement behind it is not a pass, and an empty list is not a good mesh.

Tonight's delivery (job cba7ac69, 279,286,964 cells, 2 regions) is honest about almost everything
except what the panel's own bars mean, and both halves of that are in these two files:

  - `face_quality` published `"max": float(no.max()) if ni else 0.0` for non-orthogonality. A
    region with NO INTERNAL FACES has no non-orthogonality at all - the metric lives on the faces
    BETWEEN two cells - and 0.0 is the best possible reading of it. So a single-cell region came
    back claiming a perfect mesh, from no data, and nothing downstream could tell that apart from
    a measurement. `boundary_quality` did the same for a metric checkMesh wrote for no patch of
    no rank.

  - the two hotspot producers gave `[]` OPPOSITE meanings. `boundary_quality` ships the worst N
    whether or not they cleared the bar and flags them `over_bar`; `face_quality` returned []
    whenever nothing cleared one, which is every metric of every mesh delivered so far.
    ui/js/viewer/viewer.js knows only the second meaning and says so out loud - it disables
    "Worst" with the title "this mesh shipped no per-face quality, so there is no worst face to
    fly to". On a mesh small enough for face_quality's numpy path that is false: the quality WAS
    measured, published and painted, and only the places were withheld.

Nothing here changes what the viewer DRAWS. `buildAreas` keeps `h.metric===m&&h.value>lim`, so an
under-bar hotspot makes no area and no marker; it is a place the camera can be sent.
"""
from __future__ import annotations

import json

import numpy as np
from tests.foam_fixtures import _foam, write_decomposed_row_of_hexes, write_row_of_hexes

from meshpipeline.render import boundary_index as B
from meshpipeline.render import boundary_quality as Q
from meshpipeline.render import face_quality as FQ

#: The single hex's eight corners, p(ix,iy,iz) = ix*4 + iy*2 + iz - the same numbering
#: `write_row_of_hexes` uses, so the windings below are that fixture's windings.
_HEX_FACES = {
    "inlet": [0, 1, 3, 2],          # x=0, normal -x
    "outlet": [4, 6, 7, 5],         # x=1, normal +x
    "wall": [[0, 4, 5, 1], [2, 3, 7, 6], [0, 2, 6, 4], [1, 5, 7, 3]],
}


def write_one_hex(polymesh):
    """ONE unit hex as a polyMesh: six boundary faces and not a single internal one.

    The shape a single-cell region really has, and the shape `volume_quality` hands
    `quality_fields_of` when a vmtk or gmsh delivery is one wedge or one pyramid
    (tests/unit/render/test_volume_quality.py::test_wedges_and_pyramids_close_their_cells_too
    runs exactly that through this code). Written as a polyMesh rather than built in memory so the
    reader is exercised too - `neighbour` is a legal list of zero labels, not an absent file.
    """
    polymesh.mkdir(parents=True, exist_ok=True)
    pts = [f"({ix} {iy} {iz})" for ix in range(2) for iy in range(2) for iz in range(2)]
    faces = [_HEX_FACES["inlet"], _HEX_FACES["outlet"], *_HEX_FACES["wall"]]
    _foam(polymesh / "points", "vectorField", "points", len(pts), pts)
    _foam(polymesh / "faces", "faceList", "faces", len(faces),
          [f"{len(f)}(" + " ".join(str(i) for i in f) + ")" for f in faces])
    _foam(polymesh / "owner", "labelList", "owner", len(faces), ["0"] * len(faces))
    _foam(polymesh / "neighbour", "labelList", "neighbour", 0, [])
    body = [f"    {name}\n    {{\n        type {ptype};\n"
            f"        nFaces {n};\n        startFace {start};\n    }}"
            for name, ptype, start, n in (("inlet", "patch", 0, 1), ("outlet", "patch", 1, 1),
                                          ("wall", "wall", 2, 4))]
    _foam(polymesh / "boundary", "polyBoundaryMesh", "boundary", len(body), body)


# ------------------------------------------- a figure nobody measured is not published ----
def test_a_region_with_no_internal_faces_publishes_no_non_orthogonality(tmp_path):
    write_one_hex(tmp_path / "polyMesh")
    q = FQ.quality_fields(tmp_path / "polyMesh", non_ortho_limit=65.0)
    assert q is not None, "a one-cell region still has a boundary to colour"
    md = q["metrics"]["non_ortho"]
    # zero internal faces is a READING and it stays; the figures taken off them cannot exist
    assert md["n_faces"] == 0
    assert "max" not in md, f"a maximum non-orthogonality from no internal face: {md.get('max')!r}"
    assert "n_over" not in md, "nothing measured cannot be nothing over the bar"
    assert md["limit"] == 65.0, "the bar itself is the caller's and is always known"
    # and the two metrics that DO have data on a one-cell mesh are untouched
    assert q["metrics"]["skewness"]["max"] >= 0.0
    assert q["metrics"]["aspect_ratio"]["max"] == 1.0           # a unit cube reads 1
    assert q["metrics"]["aspect_ratio"]["n_faces"] == 6
    # there is no worst non-orthogonal face either, and that is not a passing metric
    assert [h for h in q["hotspots"] if h["metric"] == "non_ortho"] == []


def test_a_mesh_with_internal_faces_still_publishes_the_figures(tmp_path):
    # THE OTHER HALF OF THE GUARD ABOVE: the keys must go missing only when the data does.
    write_row_of_hexes(tmp_path / "polyMesh")
    md = FQ.quality_fields(tmp_path / "polyMesh", non_ortho_limit=65.0)["metrics"]["non_ortho"]
    assert md["n_faces"] == 2 and md["max"] == 0.0 and md["n_over"] == 0


def test_the_sidecar_publishes_no_maximum_when_checkmesh_measured_nothing(tmp_path):
    # An all-NaN field is "checkMesh wrote this for no patch of no rank". The writers refuse to
    # produce one (write_quality counts what it wrote; write_quality_decomposed gates on
    # `isfinite().any()`), so the one that has to be honest about it is the READER - a sidecar is
    # a file on disk that can be replaced, truncated or written by a hand-run script.
    pm = tmp_path / "constant" / "fluid" / "polyMesh"
    write_row_of_hexes(pm)
    idx_meta = B.write_index(pm, region="fluid")
    idx = B.open_index(pm)
    n = idx.n_faces
    out = Q.quality_dir(pm)
    out.mkdir(parents=True, exist_ok=True)
    (out / "non_ortho.f32").write_bytes(np.full(n, np.nan, dtype=np.float32).tobytes())
    (out / "meta.json").write_text(json.dumps({
        "version": Q.QUALITY_VERSION, "region": "fluid", "n_faces": int(n),
        "basis": {"non_ortho": Q.FIELDS["non_ortho"]},
        "source": "checkMesh -writeFields",
        "fields": {"non_ortho": Q.FIELD_FILES["non_ortho"]},
        "index": {"n_faces": int(n), "first_face": int(idx_meta["first_face"]),
                  "patches": [{"name": str(p["name"]), "n_faces": int(p["n_faces"])}
                              for p in idx.patches]},
    }))

    q = Q.quality_fields_from_sidecar(pm, non_ortho_limit=65.0)
    assert q is not None, "the per-face arrays still travel; it is the figures that cannot"
    md = q["metrics"]["non_ortho"]
    assert "max" not in md, f"a maximum off an all-NaN field: {md.get('max')!r}"
    assert "n_over" not in md, "nothing measured cannot be nothing over the bar"
    # `scale_to` IS the mesh's own maximum, so it cannot be published either - and a 0 would read
    # to the client as a closed colour scale (`md.scale_to>0`), a second claim from no data
    assert "scale_to" not in md and "floor" not in md
    assert md["n_faces"] == n and md["basis"] == "owner_cell"
    assert "min" not in md and "mean" not in md
    assert [h for h in q["hotspots"] if h["metric"] == "non_ortho"] == []


# ------------------------------------------------ one meaning for an empty hotspot list ----
def _hot(q, metric):
    return [h for h in q["hotspots"] if h["metric"] == metric]


def test_a_passing_mesh_still_names_its_worst_faces_and_says_they_are_inside_the_bar(tmp_path):
    from tests.foam_fixtures import ROW_SHEAR

    write_row_of_hexes(tmp_path / "polyMesh", shear_last_y=ROW_SHEAR)
    # the sheared internal face reads 68.2 degrees, so a 70-degree bar is a mesh that passes
    q = FQ.quality_fields(tmp_path / "polyMesh", non_ortho_limit=70.0)
    assert q["metrics"]["non_ortho"]["n_over"] == 0, "this fixture is the PASSING case"
    hot = _hot(q, "non_ortho")
    assert hot, "a mesh that passes still has a worst face, and the viewer flies to it"
    assert all(h["over_bar"] is False for h in hot), "and the reader is told it cleared the bar"
    assert hot[0]["value"] == max(h["value"] for h in hot), "worst first"
    # the places are real places on the mesh, not placeholders
    assert all(np.isfinite([h["x"], h["y"], h["z"]]).all() for h in hot)
    assert all(h["cell_faces"] == 6 for h in hot)
    # every metric, not just the one: all three clear their bars on this fixture
    for metric in ("skewness", "aspect_ratio"):
        assert _hot(q, metric), f"{metric} published no worst face on a passing mesh"
        assert all(h["over_bar"] is False for h in _hot(q, metric))


def test_a_failing_mesh_flags_its_hotspots_as_over_the_bar(tmp_path):
    from tests.foam_fixtures import ROW_SHEAR

    write_row_of_hexes(tmp_path / "polyMesh", shear_last_y=ROW_SHEAR)
    q = FQ.quality_fields(tmp_path / "polyMesh", non_ortho_limit=65.0)
    hot = _hot(q, "non_ortho")
    assert len(hot) == 1 and hot[0]["over_bar"] is True
    # the over-bar list is still ONLY the faces over the bar - this is what the viewer draws
    assert all(h["value"] > 65.0 for h in hot)
    # and the metrics that passed on the same mesh say so on the same list
    assert all(h["over_bar"] is False for h in _hot(q, "skewness"))


def test_both_producers_agree_on_what_an_empty_list_means(tmp_path):
    """The contract itself: one viewer reads both lists and can hold one meaning for empty.

    `boundary_quality._sidecar_hotspots` has shipped `over_bar` since the distribution landed;
    this is the assertion that `face_quality._hotspots` now ships the same key with the same
    sense, so viewer.js's `h.over_bar===false` branch fires on both paths.
    """
    write_row_of_hexes(tmp_path / "polyMesh")
    q = FQ.quality_fields(tmp_path / "polyMesh", non_ortho_limit=65.0)
    centroids = np.zeros((14, 3))
    sidecar = Q._sidecar_hotspots("non_ortho", np.zeros(14, dtype=np.float32), 65.0,
                                  centroids, np.zeros(14, dtype=np.int64), ["wall"])
    assert sidecar and all(h["over_bar"] is False for h in sidecar)
    mine = _hot(q, "skewness")
    assert mine, "face_quality must not return [] for a metric that merely passed"
    assert {"metric", "value", "over_bar", "x", "y", "z", "patch"} <= set(mine[0])
    assert set(sidecar[0]) <= set(mine[0]), "the sidecar's shape is a subset of face_quality's"


# ------------------------------------------- the skip that read as a broken mesh ----
def test_a_decomposed_case_is_skipped_as_decomposed_not_as_a_missing_points_file(tmp_path, caplog):
    # MEASURED ON THE DELIVERY: both regions logged "no points file", which reads as a half
    # written mesh. The mesh was whole; it was never reconstructed. The points are one per rank.
    write_decomposed_row_of_hexes(tmp_path, ranks=2, n_cells=4, region="fluid")
    pm = tmp_path / "constant" / "fluid" / "polyMesh"
    pm.mkdir(parents=True, exist_ok=True)
    (pm / "boundary").write_bytes(
        (tmp_path / "processor0" / "constant" / "fluid" / "polyMesh" / "boundary").read_bytes())

    with caplog.at_level("INFO", logger="meshpipeline.render.face_quality"):
        assert FQ.quality_fields(pm, non_ortho_limit=65.0) is None
    said = " ".join(r.getMessage() for r in caplog.records)
    # A PHRASE, NOT THE WORD. The message carries the mesh's path and pytest's tmp_path is named
    # after this test, so a bare "decomposed" would be satisfied by the directory name alone and
    # the assertion would pass against the pre-fix module.
    assert "this case is decomposed" in said and "2 rank(s)" in said, said
    assert "processor*/constant/fluid/polyMesh/" in said, said
    assert "no points file" not in said, said


def test_a_genuinely_missing_mesh_still_says_so(tmp_path, caplog):
    # the reason above must not swallow the plain case: no boundary, nothing decomposed, no mesh
    (tmp_path / "polyMesh").mkdir()
    with caplog.at_level("INFO", logger="meshpipeline.render.face_quality"):
        assert FQ.quality_fields(tmp_path / "polyMesh", non_ortho_limit=65.0) is None
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "no points file" in said and "this case is decomposed" not in said, said
