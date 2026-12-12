"""CHAT-N2 (dev, 12 Dec): "brick mesh, 4 mm" was asked "What is the mesh for - structural FEA, thermal, or CFD?" while
"hex mesh, 4 mm" went straight to "Okay, an FEA mesh". Every word for the hexahedral element is one shared set
(contracts/element_words), read alike by the purpose reader, the mesh-as reading and the model reader."""
from __future__ import annotations

import pytest

from meshpipeline.application import purpose_map as pm
from meshpipeline.contracts import element_words as EW

HEX_ASKS = ["hex mesh, 4 mm", "brick mesh, 4 mm", "bricks, 4 mm", "brick elements, 4 mm", "mesh it with bricks",
            "hexa mesh", "hexes please", "hexahedral mesh", "CHEXA 4 mm", "C3D8 4 mm", "C3D8R, 3 mm",
            "hex 4 mm", "all hex"]


@pytest.mark.parametrize("words", HEX_ASKS)
def test_a_hex_word_alone_is_an_fea_solid_model(words):
    reading = pm.read_purpose(words)
    assert reading.route == pm.ROUTE_FEA, (words, reading)
    assert pm.mesh_as_of(words).value == pm.MESH_SOLID


@pytest.mark.parametrize("words", HEX_ASKS)
def test_every_reader_takes_the_same_words(words):
    from meshpipeline.agents.intake import model_spec_reader as MSR
    from meshpipeline.agents.intake import reply_writer as RW
    assert EW.says_hex(words)
    assert MSR._HEX.search(words) and MSR._SOLID.search(words)
    assert RW._MODEL_WORDS["hexahedra"].search(words)


@pytest.mark.parametrize("words", ["mesh the hex nut, 4 mm", "the hex bolt", "a brick wall", "hex key holder",
                                   "a hexagonal flange", "hex core mesh for the airflow"])
def test_a_part_or_cfd_name_is_not_the_element(words):
    assert not EW.says_hex(words), words


def test_bricks_taken_back_are_not_read():
    assert pm.mesh_as_of("no bricks, tets are fine").unsure
