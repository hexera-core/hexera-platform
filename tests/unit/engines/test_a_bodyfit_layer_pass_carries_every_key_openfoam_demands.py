# Responsibility: A bodyfit layer pass does not die hours in on a key it could have carried, and the quality floor is built from a volume and not an edge.
# Owns: engines/bodyfit/dicts.py's addLayersControls, its meshQualityControls floor, and which patch the layers name.
# Boundaries: dict text only. Whether a layer pass worked is native.py's verdict reading.
"""Three ways a layer pass was going to fail AFTER the whole snap had been paid for.

The layer path on this route has never been run end to end, and reading the dict it writes against
the shipped `caseDicts/mesh/generation/snappyHexMeshDict` says why it could not have been:

  1. SIX MANDATORY KEYS WERE MISSING. `addLayersControls` reads most of its keys with `get<>`, which
     is a fatal error when the key is absent - and the read happens when the LAYER pass starts,
     after castellation and the snap. On a real plate that is hours of work thrown away for a line
     of dictionary. The six: `nRelaxIter`, `nSmoothNormals`, `nSmoothThickness`,
     `maxFaceThicknessRatio`, `minMedialAxisAngle`, `nBufferCellsNoExtrude`.

  2. `meshQualityControls` HAD NO `relaxed` SUB-DICT. It is read with `subDict` once the layer loop
     reaches `nRelaxedIter`, which is iteration 3 here, so a layered run reaches it.

  3. THE LAYER ENTRY NAMED A PATCH THAT CANNOT EXIST YET. `fluid_to_solid` is made by
     `splitMeshRegions`, and snappy runs before the split. With that name the layer pass added ZERO
     layers, exited 0, and printed a warning nothing reads - the same silent-zero failure
     `native.layers_were_added` exists to catch. The faceZone snappy writes for a zoned surface
     carries the zone's name, and the layers dict accepts a faceZone there.

AND THE QUALITY FLOOR WAS BUILT FROM THE WRONG QUANTITY. `minVol` is an absolute face-pyramid
volume and a pyramid is about a sixth of the cell, but the floor was `min(target) ** 3` - the
shortest EDGE cubed, which on this anisotropic cell is 169x smaller than the cell itself. That is
5.48 orders of headroom where the constant claims four.
"""
from __future__ import annotations

import math

from meshpipeline.engines.bodyfit import dicts, native
from meshpipeline.engines.bodyfit.plan import Box, plan_for_passages

CHANNEL = 100.63e-6
BAND = 1.500e-3

#: Every key the shipped `caseDicts/mesh/generation/snappyHexMeshDict` carries in
#: `addLayersControls`, read out of the image on 2026-11-30.
SHIPPED_LAYER_KEYS = (
    "featureAngle", "slipFeatureAngle", "nLayerIter", "nRelaxedIter", "nRelaxIter", "nGrow",
    "nSmoothSurfaceNormals", "nSmoothNormals", "nSmoothThickness", "maxFaceThicknessRatio",
    "maxThicknessToMedialRatio", "minMedialAxisAngle", "nMedialAxisIter",
    "nBufferCellsNoExtrude",
)

#: The six that were missing, named so a regression says which one came back.
WERE_MISSING = ("nRelaxIter", "nSmoothNormals", "nSmoothThickness", "maxFaceThicknessRatio",
                "minMedialAxisAngle", "nBufferCellsNoExtrude")


def _plan():
    dom = Box("plate", (0.0, 0.0201102, 0.0), (0.1775, 0.0619462, 0.101))
    fine = Box("fine", (0.0361, 0.0216102, 0.0286), (0.0938, 0.0231102, 0.0786))
    return plan_for_passages(dom, fine, CHANNEL, BAND)


def _layered():
    return dicts.snappy(_plan(), inside_solid=(0.001, 0.021, 0.001), surface="coolant.stl",
                        zone="fluid", castellate=False, layers=8, layer_patch="fluid")


def test_every_key_openfoam_reads_without_a_default_is_written():
    text = _layered()
    body = text.split("addLayersControls", 1)[1]
    missing = [k for k in SHIPPED_LAYER_KEYS if f"    {k} " not in body]
    assert not missing, (
        f"{missing} would be read with get<> when the LAYER pass starts, which is after the whole "
        f"snap is paid for")


def test_the_six_that_were_missing_are_named_in_the_test_and_present_in_the_dict():
    body = _layered().split("addLayersControls", 1)[1]
    for k in WERE_MISSING:
        assert f"    {k} " in body, f"{k} is one of the six that killed the layer pass"


def test_the_relaxed_quality_subdict_is_there_because_the_layer_loop_reaches_it():
    text = _layered()
    quality = text.split("meshQualityControls", 1)[1]
    assert "relaxed" in quality, (
        "subDict is a fatal error when absent, and nRelaxedIter is 3 here so a layered run gets "
        "there")
    # and the loop really does reach it, or this dict entry would be dead weight
    assert "nRelaxedIter 3" in text


def test_the_layers_name_a_face_zone_and_not_a_patch_the_split_has_not_made_yet():
    st = native.stages(_plan(), surface="coolant.stl", fluid_zone="fluid", solid_zone="solid",
                       inside_solid=(0.001, 0.021, 0.001), layers=8)
    snap = next(s for s in st if s.name == "snappyHexMesh")
    assert "fluid_to_solid" not in snap.dict_text, (
        "splitMeshRegions makes that patch and snappy runs before the split: with that name the "
        "layer pass added zero layers and exited 0")
    layers_block = snap.dict_text.split("    layers", 1)[1].split("expansionRatio", 1)[0]
    assert "fluid { nSurfaceLayers 8; }" in layers_block


def test_no_layer_block_is_written_when_no_layers_were_asked_for():
    text = dicts.snappy(_plan(), inside_solid=(0.001, 0.021, 0.001), surface="coolant.stl",
                        zone="fluid", castellate=False)
    assert "addLayers       false;" in text
    assert "layers {}" in text


# ------------------------------------------------------------------------ the quality floor
def test_the_face_pyramid_floor_is_built_from_the_cell_volume_and_not_its_shortest_edge():
    p = _plan()
    mv = dicts.min_vol_for(p)
    cell = math.prod(p.delivered_m)
    pyramid = cell / 6.0
    assert math.isclose(mv, pyramid * dicts.MIN_VOL_SAFETY, rel_tol=1e-12)
    # the old form, for the record: the shortest edge cubed is 169x smaller than this cell
    edge_cubed = min(p.delivered_m) ** 3
    assert cell / edge_cubed > 150
    assert mv > edge_cubed * dicts.MIN_VOL_SAFETY


def test_the_floor_sits_four_orders_under_the_pyramid_it_is_protecting_and_not_five():
    p = _plan()
    pyramid = math.prod(p.delivered_m) / 6.0
    headroom = math.log10(pyramid / dicts.min_vol_for(p))
    assert 3.9 < headroom < 4.1, f"{headroom:.2f} orders, and the constant claims four"


def test_the_shipped_absolute_floor_sits_above_this_cells_pyramid_which_is_the_trap():
    """1e-13 m3 against a pyramid of 1.39e-14: every face of a perfect mesh reads illegal and
    layers go to 0% at exit code 0."""
    p = _plan()
    pyramid = math.prod(p.delivered_m) / 6.0
    assert pyramid < 1e-13
    assert 1e-13 / pyramid > 7.0, (
        "7.19x, and the 2,156,011x this was once quoted at was the ratio to min_vol_for's own "
        "output measured against the shortest edge cubed - not to a pyramid this mesh has")


def test_the_floor_follows_the_cell_the_mesh_gets_and_not_the_one_it_asked_for():
    """On a domain that does not divide onto its background the two differ, and the floor has to
    sit under the cell that exists."""
    lo = (0.036094, 0.0216102, 0.052097)
    w = 805.038e-6
    dom = Box("window", lo, (lo[0] + w, lo[1] + BAND, lo[2] + w))
    p = plan_for_passages(dom, Box("fine", dom.lo, dom.hi), CHANNEL, BAND, metal_cell_m=CHANNEL)
    assert p.delivered_m != p.target_m
    assert math.isclose(dicts.min_vol_for(p),
                        math.prod(p.delivered_m) / 6.0 * dicts.MIN_VOL_SAFETY, rel_tol=1e-12)
