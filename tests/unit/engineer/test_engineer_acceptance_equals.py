"""An "equals" line meets its bar when the measured number is the asked one, whatever its spelling (a median layer
count of 5.0 against "5 layers"); a word (an engine) still has to be the same word."""
from meshpipeline.engineer import acceptance as ACC


def _line(eq):
    return {"id": "layers", "says": "5 layers", "kind": "asked", "measure": {"what": "layer_count"}, "equals": eq}


def test_a_measured_count_meets_the_same_count_asked():
    assert ACC.within(_line(5), 5.0) is True and ACC.miss(_line(5), 5.0) == 0.0
    assert ACC.within(_line("5"), 5) is True
    assert ACC.within(_line(5), 4.0) is False and ACC.miss(_line(5), 4.0) == 1.0


def test_a_word_is_still_compared_as_a_word():
    line = {**_line("bodyfit"), "measure": {"what": "engine"}}
    assert ACC.within(line, "bodyfit") is True and ACC.within(line, "gmsh") is False
