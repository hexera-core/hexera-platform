# Responsibility: Verify NOTE-spec13 and NOTE-spec14 in small pieces: the one units sentence tells the truth for the
# analysis model's decks (N, mm, t, MPa - never "metres"), a run record states its files' unit, and a swept hex plate
# gets at least the elements through the thickness the user asked (ours otherwise).
# Boundaries: pure - no CAD and no mesher; the prism stack is a stand-in object.
from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from meshpipeline.contracts import mesh_units as MU
from meshpipeline.engines import model_spec as msp
from meshpipeline.engines import plate_sweep as ps


def test_the_units_sentence_says_the_decks_unit_set():
    words = MU.export_units_words(files="mm")
    assert "millimetres" in words and "N, mm, t, MPa" in words and "metres" not in words.replace("millimetres", "")
    assert "metres" in MU.export_units_words()                       # the plain mesh routes, as before
    assert MU.files_unit({"model_route": True}) == "mm"
    assert MU.files_unit({"files_unit": "m"}) == "m"
    assert MU.files_unit({}) == MU.COMPLETED_MESH_UNIT.value


def test_the_model_download_list_names_its_decks_and_says_no_ansys_file():
    from meshpipeline.engines import model_route as MR
    from meshpipeline.engines import shell_delivery as SD

    files = {f for f, _w in SD.MODEL_CONTAINS}
    assert {name for _k, name in MR.DECKS} <= files                  # every deck the route writes is listed
    assert not any(f.endswith(".cdb") for f in files)                # no Ansys file is promised
    assert "millimetres" in SD.MODEL_LATER and "No Ansys file" in SD.MODEL_LATER and "metres." not in SD.MODEL_LATER


def _prism(height: float):
    slab = SimpleNamespace(lo=0.0, hi=height, prismatic=True)
    return SimpleNamespace(slabs=[slab], occupied=np.array([[True]]))


def test_a_swept_plate_gets_the_elements_through_the_thickness_asked():
    pr = _prism(30.0)
    assert ps.layer_counts(pr, 10.0) == [3]                          # 30 mm at 10 mm: three layers
    assert ps.layer_counts(pr, 40.0) == [ps.MIN_LAYERS]             # ours: at least two
    assert ps.layer_counts(pr, 40.0, min_layers=5) == [5]           # the user's five win
    assert ps.layer_counts(pr, 5.0, min_layers=4) == [6]            # the size already gives more


def test_the_adapter_reads_the_count_through_the_wall():
    spec = msp.read_spec({"options": {"wall_elements": 4, "modes": 12}})
    assert spec.wall_elements == 4 and spec.modes == 12
    assert msp.read_spec({"options": {"wall_elements": "lots"}}).wall_elements is None
