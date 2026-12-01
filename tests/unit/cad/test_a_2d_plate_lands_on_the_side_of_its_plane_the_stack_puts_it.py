# Responsibility: Which SIDE of its plane a 2D plate's material lies on, and what counts as material when its gap is measured.
# Owns: ecxml_build._Span, _volume_spans, _plate_planes, _gap_against, _side_for and the order of the tests in _plate.
# Boundaries: THAT the thickness comes from the gap rather than the declaration is tests/unit/cad/test_the_fill_a_2d_block_declares_lands_in_the_gap_it_belongs_to.py's business, and it carries the real customer file. This file is about the nine configurations that file does not contain.
"""The gap rule was written against one file and it answered ten other shapes wrongly.

A `solid2dBlock` carries a sentinel in its `<size>` along its own normal, so its thickness has to
come from the gap its plane sits against. That rule shipped, and it is correct on the one real
customer file we have. Every case below was built and measured against the version that shipped.

THE SIGN OF THE PLANE IS NOT AN INSTRUCTION, which is the measurement the whole design rests on.
In the real chip BOTH `solid2dBlock`s are declared `+xy` and they need OPPOSITE sides: the 50 um
underfill's void is above its plane and the C4 underfill's 70 um void is below it. Every 2D object
in that file is `+xy`. So the sign names the plane family, not a direction, and a fix that honoured
it would have broken the only file we have. The geometry decides wherever it can and the sign only
breaks a tie the geometry leaves.

WHAT WAS MEASURED, each one on a built model with the real OCC solids read back:

| configuration | was | is |
|---|---|---|
| the void is BELOW the plane and open air above | the void left as AIR, plate built upward | filled |
| the plane is INSIDE a solid | the declared box cut 33.3% out of that solid | not built, with the reason |
| two plates in ONE gap | they came out SWAPPED, each in the other's place | each in its own |
| 3333 m sentinel in a real gap | dropped from the mesh | filled |
| a 200 um wide plate with a 1 mm sentinel | dropped from the mesh | filled |
| a plate under a HEAT SINK base | 66.4% of the sink overwritten | sink whole |
| a plate under an ENCLOSURE floor | 30.2% of the enclosure overwritten | enclosure whole |
| a plate in a CYLINDER's bbox corner | given a gap measured against air | measured against the ellipse |
| `-xy` with room on both sides | built on the + side | built on the - side |
| gaps equal on both sides | resolved upward silently | the sign, and the note says so |

The mechanisms, which are four and not ten:

  ONLY THE UP GAP WAS TESTED. The trigger was `thickness > up + noise`, so a declaration that fits
  the open air above was kept even when the void below was exactly its thickness. And when it did
  fire it took `"up" if up >= down else "down"` - the LARGER gap - which is backwards for a
  sentinel whose other side is open to the domain.

  A SIDE THE DOMAIN CLOSES WAS READ AS A GAP. `_gap_against` returned two distances and nothing
  about what closed them, so "70 um of void" and "2 mm of room" were the same kind of answer.

  THREE KINDS OF MATERIAL WERE INVISIBLE. An enclosure contributed nothing (its walls are
  material), a heat sink's blocks were skipped by name, and a cylinder contributed its bounding
  box, whose four corners are air.

  THE SPAN TEST RAN BEFORE THE GAP RULE. `thickness <= span` compared the DECLARATION against the
  smallest cross size, so the most extreme sentinel never reached the rule written for it, and the
  note asked the customer to "give it its real thickness in the authoring tool" - which is asking
  them to correct the authoring tool's own sentinel.
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest
from tests.unit.cad.ecxml_models import Ecxml

from meshpipeline.cad.ingest.ecxml import read_ecxml
from meshpipeline.cad.ingest.ecxml_build import (
    _Box,
    _volume,
    build,
    solid_regions_of,
)

MM = 1e-03
UM = 1e-06
W = 10.0 * MM
#: OCC carries a shape tolerance into a bounding box, and a shape the overlap rule has CUT carries
#: more of it: measured at 5.1 nm on these fixtures, on every solid alike. Ten nanometres is still
#: seven thousand times tighter than the 70 um these tests are about, and the volumes beside each
#: box assertion are exact.
BBOX = 1e-08


def _mats(d: Ecxml) -> Ecxml:
    d.material("Si", 2300, 700, 0.8, ("isotropic", 150.0))
    d.material("Cu", 8960, 385, 0.3, ("isotropic", 385.0))
    d.material("Al", 2700, 900, 0.1, ("isotropic", 201.0))
    d.material("A", 1800, 900, 0.9, ("isotropic", 16.2))
    d.material("B", 1800, 900, 0.9, ("isotropic", 24.3))
    return d


def _built(tmp_path: Path, doc: Ecxml, name: str = "m"):
    """Build a model and read every solid's z extent and volume off the BUILT OCC shapes.

    Never off the declaration: the whole point of this rule is that the two disagree.
    """
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    p = tmp_path / f"{name}.ecxml"
    p.write_bytes(doc.xml())
    r = build(read_ecxml(p))
    out = {}
    for rn, shape in solid_regions_of(r):
        b = Bnd_Box()
        BRepBndLib.Add_s(shape, b, True)
        lo, hi = b.CornerMin(), b.CornerMax()
        out[rn] = {"z": (lo.Z() * MM, hi.Z() * MM), "v": _volume(shape),
                   "y": (lo.Y() * MM, hi.Y() * MM), "x": (lo.X() * MM, hi.X() * MM)}
    return r, out


def _note_about(r, needle: str) -> str:
    hit = [n for n in r.notes if needle in n]
    assert hit, f"no note mentions {needle!r}; notes are {r.notes}"
    return " ".join(hit)


# ----------------------------------------------- the void is below the plane and air is above --
def test_a_void_below_the_plane_is_filled_even_when_there_is_room_above(tmp_path):
    """THE ORIGINAL PATHOLOGY, reached by a configuration the real file does not contain.

    A 70 um void directly below the plane and a millimetre of open air above it. The trigger
    `thickness > up + noise` is False because up is 1 mm, so the declaration was kept and built
    UPWARD into the air, leaving the void it was declared for as air - the 623x-resistance defect
    this rule exists to prevent, in a different shape.
    """
    d = _mats(Ecxml("the void is below", producer="Icepak"))
    d.block("substrate", (0, 0, 0), (W, W, 0.93 * MM), "Si")
    d.block("lid", (0, 0, 2.0 * MM), (W, W, 0.5 * MM), "Si")
    d.plate("fill", (0, 0, 1.0 * MM), (W, W, 70.0 * UM), "+xy", "A")
    r, got = _built(tmp_path, d)
    lo, hi = got["fill"]["z"]
    assert hi == pytest.approx(1.0 * MM, abs=1e-9), "the plate's top is its declared plane"
    assert lo == pytest.approx(0.93 * MM, abs=1e-9), (
        f"the 70 um void at 0.930 .. 1.000 mm is still air; the plate is at {lo} .. {hi}")
    assert "exactly this thick" in _note_about(r, "fill")


def test_an_exact_fit_on_one_side_beats_a_merely_sufficient_gap_on_the_other(tmp_path):
    """Why "exact" is the first rung of the ladder and not "fits". In the case above the
    declaration fits BOTH sides - 70 um into a 1 mm gap fits - and only one of them is the void it
    was drawn for."""
    d = _mats(Ecxml("exact beats sufficient", producer="Icepak"))
    d.block("substrate", (0, 0, 0), (W, W, 0.93 * MM), "Si")
    d.block("lid", (0, 0, 2.0 * MM), (W, W, 0.5 * MM), "Si")
    d.plate("fill", (0, 0, 1.0 * MM), (W, W, 70.0 * UM), "+xy", "A")
    _r, got = _built(tmp_path, d)
    assert got["fill"]["z"][0] == pytest.approx(0.93 * MM, abs=1e-9)
    # and the 1 mm gap above is what the declaration would have fitted into
    assert got["lid"]["z"][0] - 1.0 * MM == pytest.approx(1.0 * MM, abs=1e-9)


# ------------------------------------------------------------ the plane is inside a solid --
def test_a_plate_whose_plane_is_inside_a_solid_is_not_built_at_all(tmp_path):
    """There is no gap for it on either side, so the override could not fire - the condition needs
    `up > noise or down > noise` - and the DECLARED box was built straight through, cutting
    33.3% out of a 3 mm slab. A plate that cannot be placed is not built."""
    d = _mats(Ecxml("the plane is inside a solid", producer="Icepak"))
    d.block("slab", (0, 0, 0), (W, W, 3.0 * MM), "Si")
    d.plate("fill", (0, 0, 1.0 * MM), (W, W, 1.0 * MM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert "fill" not in got, f"the plate was built: {got.get('fill')}"
    assert got["slab"]["v"] == pytest.approx(W * W * 3.0 * MM, rel=1e-9), (
        "the slab must be whole; 100 mm3 of it was being replaced by the plate's material")
    why = _note_about(r, "fill")
    assert "100% of its footprint lies inside slab" in why, (
        "the share is in the sentence, because 51% deleting a whole plate and 49% keeping it is a "
        "knife edge the customer has to be able to see")
    assert "cut a solid open" in why
    assert not [n for n in r.notes if "verwrite" in n], (
        f"an overlap note is not the right report for this: {r.notes}")


def test_the_most_extreme_sentinel_reaches_the_rule_written_for_it(tmp_path):
    """3333 METRES, which is the value the size reader's own comment records having seen, declared
    into a real 70 um gap. `thickness <= span` ran first, so the plate was DROPPED and the note
    asked the customer to give it its real thickness in the authoring tool - which is asking them
    to correct the sentinel this rule exists to correct for them."""
    d = _mats(Ecxml("3333 metres into a 70 um gap", producer="Icepak"))
    d.block("floor", (0, 0, 0), (W, W, 1.0 * MM), "Si")
    d.block("ceiling", (0, 0, 1.07 * MM), (W, W, 0.93 * MM), "Si")
    d.plate("fill", (0, 0, 1.0 * MM), (W, W, 3333.0), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert "fill" in got, "the plate was dropped instead of filling the void it was declared for"
    lo, hi = got["fill"]["z"]
    assert (lo, hi) == (pytest.approx(1.0 * MM, abs=1e-9), pytest.approx(1.07 * MM, abs=1e-9))
    assert "sentinel" in _note_about(r, "fill")
    assert not r.sidecar["baffles"], "it is a plate with a thickness now, not a baffle"


def test_a_narrow_plate_with_a_sentinel_is_not_dropped_for_being_narrow(tmp_path):
    """`span` is the SMALLEST cross size, so a 1 mm sentinel on a 200 um footprint failed
    `thickness <= span` and the plate vanished from the mesh. The real chip's plates are 50 x 59 mm
    so this never showed up there. The span test asks about the thickness that will be BUILT."""
    d = _mats(Ecxml("a 200 um wide plate with a 1 mm sentinel", producer="Icepak"))
    d.block("floor", (0, 0, 0), (W, W, 1.0 * MM), "Si")
    d.block("ceiling", (0, 0, 1.07 * MM), (W, W, 0.93 * MM), "Si")
    d.plate("strip", (1 * MM, 1 * MM, 1.0 * MM), (0.2 * MM, 0.2 * MM, 1.0 * MM), "+xy", "A")
    _r, got = _built(tmp_path, d)
    assert "strip" in got, "a narrow plate with a sentinel was dropped from the mesh"
    assert got["strip"]["z"] == (pytest.approx(1.0 * MM, abs=1e-9),
                                 pytest.approx(1.07 * MM, abs=1e-9))
    assert got["strip"]["v"] == pytest.approx(0.2 * MM * 0.2 * MM * 70.0 * UM, rel=1e-6)


def test_a_plate_still_becomes_a_baffle_when_its_BUILT_thickness_is_thicker_than_it_is_wide(
        tmp_path):
    """The span test is kept, moved. A plate whose gap really is thicker than the plate is wide is
    no plate, and that is still reported rather than built."""
    d = _mats(Ecxml("a tall narrow plate in a tall gap", producer="Icepak"))
    d.block("floor", (0, 0, 0), (W, W, 1.0 * MM), "Si")
    d.block("ceiling", (0, 0, 3.0 * MM), (W, W, 1.0 * MM), "Si")
    # 100 um wide, in a 2 mm gap, declared with a sentinel: the gap is 20x the width
    d.plate("post", (1 * MM, 1 * MM, 1.0 * MM), (0.1 * MM, 0.1 * MM, 50.0), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert "post" not in got
    assert any("thicker than" in str(b.get("meshed_as", "")) for b in r.sidecar["baffles"])


# ----------------------------------------------------------- two plates declared in one gap --
@pytest.mark.parametrize("order", ["as declared", "reversed"])
def test_two_plates_in_one_gap_each_get_their_own_part_of_it(tmp_path, order):
    """THE WORST OF THE TEN. `_volume_spans` held no plates at all, so each plate was invisible to
    the other's gap: both measured the whole 100 um, and the one declared 60 um up took the LARGER
    gap, which was downward, landing exactly on the lower plate's territory. The two came out
    SWAPPED, each occupying the other's place, and the only note was a benign-sounding overlap.

    A wrong thickness is a rounding question. Two materials in each other's places is a different
    thermal stack, and nothing said so.

    A plate's DECLARED plane is a surface the file states, so using it as a barrier for the others
    is not circular - it never depends on how any plate was sized, which is why both file orders
    give the same answer.
    """
    d = _mats(Ecxml("two plates in one gap", producer="Icepak"))
    d.block("floor", (0, 0, 0), (W, W, 1.0 * MM), "Si")
    d.block("ceiling", (0, 0, 1.1 * MM), (W, W, 0.9 * MM), "Si")
    plates = [("lower", 1.00, "A"), ("upper", 1.06, "B")]
    for nm, z, m in (reversed(plates) if order == "reversed" else plates):
        d.plate(nm, (0, 0, z * MM), (W, W, 1.0 * MM), "+xy", m)
    r, got = _built(tmp_path, d, name=order.replace(" ", "_"))
    assert got["lower"]["z"] == (pytest.approx(1.00 * MM, abs=1e-9),
                                 pytest.approx(1.06 * MM, abs=1e-9)), (
        "the plate declared at 1.000 mm must occupy 1.000 .. 1.060, not the other plate's place")
    assert got["upper"]["z"] == (pytest.approx(1.06 * MM, abs=1e-9),
                                 pytest.approx(1.10 * MM, abs=1e-9))
    assert got["lower"]["v"] == pytest.approx(W * W * 60.0 * UM, rel=1e-6)
    assert got["upper"]["v"] == pytest.approx(W * W * 40.0 * UM, rel=1e-6)
    assert not [n for n in r.notes if "verwrite" in n], (
        f"neither plate may overwrite the other: {r.notes}")


def test_the_two_plates_answer_does_not_depend_on_the_order_they_are_declared_in(tmp_path):
    """Stated on its own, because an order-dependent answer is a different kind of defect from a
    wrong one: it cannot be reproduced from the file alone."""
    outs = []
    for order in ("a", "b"):
        d = _mats(Ecxml("two plates", producer="Icepak"))
        d.block("floor", (0, 0, 0), (W, W, 1.0 * MM), "Si")
        d.block("ceiling", (0, 0, 1.1 * MM), (W, W, 0.9 * MM), "Si")
        pl = [("lower", 1.00, "A"), ("upper", 1.06, "B")]
        for nm, z, m in (pl if order == "a" else list(reversed(pl))):
            d.plate(nm, (0, 0, z * MM), (W, W, 1.0 * MM), "+xy", m)
        _r, got = _built(tmp_path, d, name="order" + order)
        outs.append({k: (round(v["z"][0], 12), round(v["z"][1], 12)) for k, v in got.items()})
    assert outs[0] == outs[1], f"the file order changed the geometry: {outs}"


# ------------------------------------------------------ what counts as material in the gap --
def test_a_heat_sinks_blocks_close_a_gap(tmp_path):
    """`_volume_spans` skipped anything carrying the heatsink flag, because the main loop skips
    them to GROUP them and the skip was copied. So a plate in the 70 um gap under a sink base read
    its gap to the top of the domain, kept its declared millimetre, and overwrote 66.4% of the
    sink - 93 mm3 - with one generic overlap note."""
    d = _mats(Ecxml("a plate under a heat sink", producer="Icepak"))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (13 * MM, 13 * MM, 13 * MM))
    d.block("die", (0, 0, 0), (W, W, 1.0 * MM), "Si")
    d.heatsink("sink", [("base", (0, 0, 1.07 * MM), (W, W, 1.0 * MM), "Al", 0.0),
                        ("fin1", (0, 0, 2.07 * MM), (1 * MM, W, 4.0 * MM), "Al", 0.0)])
    d.plate("tim", (0, 0, 1.0 * MM), (W, W, 1.0 * MM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert got["tim"]["z"] == (pytest.approx(1.0 * MM, abs=1e-9),
                               pytest.approx(1.07 * MM, abs=1e-9))
    assert got["sink"]["v"] == pytest.approx(W * W * 1.0 * MM + 1 * MM * W * 4.0 * MM, rel=1e-6), (
        "the heat sink must be whole")
    assert not [n for n in r.notes if "verwrite" in n]


def test_an_enclosures_wall_slabs_close_a_gap_and_its_air_does_not(tmp_path):
    """An enclosure is not in `_VOLUME_KINDS` because its box is mostly AIR, and it therefore
    contributed nothing at all: 93 mm3 of a 1 mm underfill driven through an enclosure floor,
    30.2% of it. Only its wall slabs are material, and those are what the gap sees."""
    d = _mats(Ecxml("a plate under an enclosure floor", producer="Icepak"))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (13 * MM, 13 * MM, 13 * MM))
    d.block("die", (0, 0, 0), (W, W, 1.0 * MM), "Si")
    d.enclosure("case", (0, 0, 1.07 * MM), (W, W, 5.0 * MM), "Al", 1.0 * MM)
    d.plate("tim", (0, 0, 1.0 * MM), (W, W, 1.0 * MM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert got["tim"]["z"] == (pytest.approx(1.0 * MM, abs=1e-9),
                               pytest.approx(1.07 * MM, abs=1e-9))
    hollow = W * W * 5.0 * MM - 8 * MM * 8 * MM * 3.0 * MM
    assert got["case"]["v"] == pytest.approx(hollow, rel=1e-6), "the enclosure must stay hollow"
    assert not [n for n in r.notes if "verwrite" in n]


def test_a_cylinders_gap_is_measured_against_the_ellipse_and_not_its_bounding_box(tmp_path):
    """`snapped(o)` gives a cylinder's BOUNDING BOX while `_occ_cylinder` builds the real ellipse,
    so the four bbox corners read as material where there is air. A 1 mm square plate in the
    corner of a 10 mm post's bbox, 1.3 mm clear of the circle, was handed that post's 70 um
    clearance as its thickness: a measurement taken against material that is not over its
    footprint."""
    d = _mats(Ecxml("a plate in a cylinder bbox corner", producer="Icepak"))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (13 * MM, 13 * MM, 13 * MM))
    d.block("floor", (0, 0, 0), (W, W, 1.0 * MM), "Cu")
    d.cylinder("post", (0, 0, 1.07 * MM), (W, W, 3.0 * MM), "+xy", "Cu")
    d.plate("corner", (0, 0, 1.0 * MM), (1 * MM, 1 * MM, 1.0 * MM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert got["corner"]["z"][1] - got["corner"]["z"][0] == pytest.approx(1.0 * MM, abs=1e-9), (
        "nothing is over this plate's footprint, so the only thickness available is the "
        "declaration - and the post's 70 um is NOT it")
    import math
    assert got["post"]["v"] == pytest.approx(math.pi * (5 * MM) ** 2 * 3.0 * MM, rel=1e-4), (
        "the post must be whole; the plate was being built through it")
    assert "Nothing in the model confirms that thickness" in _note_about(r, "corner"), (
        "a kept declaration with no solid on that side must not read as a checked one")


def test_the_span_over_test_is_the_ellipse_itself(tmp_path):
    """The unit behind the case above, stated on its own so the geometry is not inferred from a
    build. A rectangle meets an ellipse when the rectangle's nearest point to the centre is inside
    it, which is exact - an inscribed-box approximation would read a gap too LARGE and drive a
    plate through the post rather than under-sizing it.

    Imported inside the test on purpose: every other test in this file is about BUILT geometry and
    must fail on the broken version for its own reason, not because this name is new.
    """
    from meshpipeline.cad.ingest.ecxml_build import _Span

    post = _Span(_Box((0.0, 0.0, 1.0), (10.0, 10.0, 4.0)), "post", elliptical=2)
    corner = _Box((0.0, 0.0, 0.0), (1.0, 1.0, 1.0))
    middle = _Box((4.0, 4.0, 0.0), (6.0, 6.0, 1.0))
    edge = _Box((0.0, 4.0, 0.0), (1.0, 6.0, 1.0))
    assert not post.over(corner, 2, 0.0), "the bbox corner is air"
    assert post.over(middle, 2, 0.0), "the centre is solid"
    assert post.over(edge, 2, 0.0), "the left edge at mid height is on the circle"
    # and a box-shaped span is unaffected by any of it
    box = _Span(_Box((0.0, 0.0, 1.0), (10.0, 10.0, 4.0)), "box")
    assert box.over(corner, 2, 0.0)


# ----------------------------------------------------- the sign, which is a tie-break only --
def test_a_minus_plane_puts_its_material_below_when_nothing_else_decides(tmp_path):
    """A kept declaration was always built UPWARD, because the box is `[location, location+size]`
    and nothing read the sign. So a `-xy` plate could never be built on the side it was declared
    for. With equal room on both sides the sign is the only signal there is."""
    d = _mats(Ecxml("a -xy plate with room on both sides", producer="Icepak"))
    d.block("lower", (0, 0, 0), (W, W, 0.93 * MM), "Si")
    d.block("upper", (0, 0, 1.07 * MM), (W, W, 0.93 * MM), "Si")
    d.plate("fill", (0, 0, 1.0 * MM), (W, W, 70.0 * UM), "-xy", "A")
    r, got = _built(tmp_path, d)
    assert got["fill"]["z"] == (pytest.approx(0.93 * MM, abs=1e-9),
                                pytest.approx(1.0 * MM, abs=1e-9)), (
        "a -xy plate's material lies BELOW its plane")
    assert "- sign is taken to mean below" in _note_about(r, "fill")


def test_the_sign_never_overrules_the_geometry(tmp_path):
    """THE MEASUREMENT THE DESIGN RESTS ON. In the real chip both plates are `+xy` and they need
    opposite sides, so the sign cannot be an instruction. Here a `+xy` plate's void is BELOW it
    and the geometry wins: honouring the sign would put the material in the air above."""
    d = _mats(Ecxml("a +xy plate whose void is below", producer="Icepak"))
    d.block("substrate", (0, 0, 0), (W, W, 0.93 * MM), "Si")
    d.block("lid", (0, 0, 2.0 * MM), (W, W, 0.5 * MM), "Si")
    d.plate("fill", (0, 0, 1.0 * MM), (W, W, 70.0 * UM), "+xy", "A")
    _r, got = _built(tmp_path, d)
    assert got["fill"]["z"][0] == pytest.approx(0.93 * MM, abs=1e-9)


def test_an_ambiguous_plate_says_in_words_that_the_file_did_not_decide(tmp_path):
    """Gaps of exactly 70 um above AND below a 70 um declaration. Nothing in the geometry decides
    it, it was resolved upward in silence, and silence is the thing this whole rule exists to
    stop. The choice is the same; what is new is that the customer is told there was one."""
    d = _mats(Ecxml("70 um above and below", producer="Icepak"))
    d.block("lower", (0, 0, 0), (W, W, 0.93 * MM), "Si")
    d.block("middle", (0, 0, 1.07 * MM), (W, W, 0.1 * MM), "Si")
    d.plate("fill", (0, 0, 1.0 * MM), (W, W, 70.0 * UM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert got["fill"]["z"] == (pytest.approx(1.0 * MM, abs=1e-9),
                                pytest.approx(1.07 * MM, abs=1e-9))
    why = _note_about(r, "fill")
    assert "nothing in the model decides which side" in why
    assert "70 um above to middle" in why and "70 um below to lower" in why


# ----------------------------------------- the gap is not one number over a whole footprint --
def test_a_sliver_of_a_neighbour_does_not_set_the_whole_layers_thickness(tmp_path):
    """The cross-overlap test counted ANY overlap, however small, and then took that body's whole
    span as the plate's gap. A post overlapping a 10 mm plate by 10 um - 0.1% of the footprint -
    set the WHOLE layer to 10 um where 99.9% of it had 500 um, so 99.8% of a declared layer was
    left as air.

    The gap each body leaves is weighted by the share of the footprint it covers, and the plate
    takes the thinnest gap that covers half of itself. Over the 0.1% it does not cover, the plate
    and the post overlap and the embedded solid wins, which is JEP181A 4.5.1 doing its job.
    """
    d = _mats(Ecxml("a 10 um sliver of a tall post", producer="Icepak"))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (13 * MM, 13 * MM, 13 * MM))
    d.block("floor", (0, 0, 0), (W, W, 1.0 * MM), "Si")
    d.block("ceiling", (0, 0, 1.5 * MM), (W, W, 1.0 * MM), "Si")          # a 500 um gap
    d.block("post", (W - 0.01 * MM, 0, 1.01 * MM), (2.0 * MM, W, 1.0 * MM), "Cu")
    d.plate("layer", (0, 0, 1.0 * MM), (W, W, 1.0 * MM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert got["layer"]["z"] == (pytest.approx(1.0 * MM, abs=BBOX),
                                 pytest.approx(1.5 * MM, abs=BBOX)), (
        "0.1% of the footprint must not decide 100% of the layer")
    assert got["layer"]["v"] == pytest.approx(W * W * 500.0 * UM, rel=1e-6)
    assert "VARIES across its footprint" in _note_about(r, "layer")


def test_a_body_crossing_one_percent_of_the_footprint_does_not_delete_the_plate(tmp_path):
    """`_gap_against` returned "no gap either side" the moment ANY body straddled the plane, so a
    0.1 mm pin crossing a 10 mm plate made the whole plate read as buried and it vanished from the
    mesh. The plane is inside a solid only when that is true of most of the plate."""
    d = _mats(Ecxml("a pin crosses 1% of the footprint", producer="Icepak"))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (13 * MM, 13 * MM, 13 * MM))
    d.block("floor", (0, 0, 0), (W, W, 1.0 * MM), "Si")
    d.block("ceiling", (0, 0, 1.07 * MM), (W, W, 1.0 * MM), "Si")
    d.block("pin", (0, 0, 0.9 * MM), (0.1 * MM, W, 0.3 * MM), "Cu")
    d.plate("layer", (0, 0, 1.0 * MM), (W, W, 1.0 * MM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert "layer" in got, "the plate was dropped because 1% of it was buried"
    assert got["layer"]["z"] == (pytest.approx(1.0 * MM, abs=BBOX),
                                 pytest.approx(1.07 * MM, abs=BBOX))
    assert not [n for n in r.notes if "not meshed" in n and "layer" in n]
    # AND WHAT THAT COSTS, stated rather than assumed. The plate keeps its whole 70 um and the
    # overlap rule gives it the 1% the pin crosses, so the PIN loses 23.3% of itself. Measured:
    assert got["layer"]["v"] == pytest.approx(W * W * 70.0 * UM, rel=1e-6)
    assert got["pin"]["v"] == pytest.approx(0.1 * MM * W * 0.3 * MM - 0.1 * MM * W * 70.0 * UM,
                                            rel=1e-6)
    pierced = [n for n in r.notes if "layer overwrite" in n and "pin" in n]
    assert pierced and "23.3% of it" in pierced[0], (
        f"the customer has to be told the pin was pierced: {r.notes}")
    # Which is the right trade - a 7 mm3 declared layer against 0.07 mm3 of a pin - but it is the
    # OVERLAP rule choosing, by file order, not this rule choosing. A pin through an underfill
    # should make the layer go around it. Left open on purpose: `_resolve_overlaps`'s precedence
    # for a plate whose thickness this rule derived is a question of its own, and it is reported.


def test_a_plate_over_two_stacks_takes_the_thinner_gap_and_says_the_gap_varies(tmp_path):
    """Half the footprint has 70 um above it and half has 500 um. One plate is one thickness, and
    the thinnest gap that reaches half the plate is the only choice that cannot overlap what the
    plate mostly faces.

    AN EXACT HALF-AND-HALF SPLIT IS THE CASE TO GET RIGHT. A strict `>` on the accumulated share
    fell through to the THICKER gap, and the plate then overwrote 43% of the lower lid.
    """
    d = _mats(Ecxml("a plate over two stacks", producer="Icepak"))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (13 * MM, 13 * MM, 13 * MM))
    d.block("floor", (0, 0, 0), (W, W, 1.0 * MM), "Si")
    d.block("lowlid", (0, 0, 1.07 * MM), (5.0 * MM, W, 1.0 * MM), "Si")
    d.block("highlid", (5.0 * MM, 0, 1.5 * MM), (5.0 * MM, W, 1.0 * MM), "Si")
    d.plate("layer", (0, 0, 1.0 * MM), (W, W, 1.0 * MM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert got["layer"]["z"] == (pytest.approx(1.0 * MM, abs=BBOX),
                                 pytest.approx(1.07 * MM, abs=BBOX)), (
        "the thinner of the two gaps is the one that cannot overlap either lid")
    assert got["lowlid"]["v"] == pytest.approx(5.0 * MM * W * 1.0 * MM, rel=1e-9), (
        "the lower lid must be whole; 43% of it was being overwritten")
    why = _note_about(r, "layer")
    assert "VARIES across its footprint" in why
    assert "70 um" in why and "500 um" in why
    assert "the only gap here" not in why, (
        "a gap that varies sevenfold across the footprint is not the only gap here")


# ----------------- the thickness is read in the file's frame and placed in the mesh's frame --
def test_the_two_paths_report_one_thickness_for_one_file(tmp_path):
    """`ecxml_place._closing` slides a plane so the neighbour of a collapsed thin layer grows into
    its place, which is deliberate and is what keeps the collapse conformal. The move is keyed by
    COORDINATE, so it catches any face on that plane - and it runs before the gap pre-passes.

    Measured on the version that measured the gap in the collapsed frame: a 0.3 um barrier
    collapsed in one stack slid an unrelated pad's face 20 mm away, and the bond line above that
    pad came out **69.7 um in `place` against 70.0 um in `build`** - two numbers for one file, in
    two reports we ship. That is the second-source-of-truth class that has already cost a
    delivery.

    So the THICKNESS is read in the declared frame, because it is a reading of the stack the
    customer declared, and the POSITION follows the mesh, because the plate would otherwise
    overlap the neighbour that grew.
    """
    from meshpipeline.cad.ingest.ecxml_place import place

    d = _mats(Ecxml("two stacks, one collapsed barrier", producer="Icepak"))
    d.material("SiN", 2300, 700, 0.8, ("isotropic", 2.0))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (32 * MM, 12 * MM, 6 * MM))
    # stack 1: a 0.3 um barrier that collapses onto the substrate below it, so the move is
    # 1.0000 -> 1.0003 and it catches every other face at 1.0000 in the model
    d.block("sub1", (0, 0, 0.4 * MM), (8 * MM, 8 * MM, 0.6 * MM), "Si")
    d.block("barrier", (0, 0, 1.0 * MM), (8 * MM, 8 * MM, 0.0003 * MM), "SiN")
    d.block("lid1", (0, 0, 1.0003 * MM), (8 * MM, 8 * MM, 1.0 * MM), "Si")
    # stack 2, twenty mm away, whose pad top is also at 1.0000 and whose void is 70 um
    d.block("pad2", (20 * MM, 0, 0.4 * MM), (8 * MM, 8 * MM, 0.6 * MM), "Cu")
    d.block("lid2", (20 * MM, 0, 1.07 * MM), (8 * MM, 8 * MM, 1.0 * MM), "Si")
    d.plate("glue2", (20 * MM, 0, 1.0 * MM), (8 * MM, 8 * MM, 1.0 * MM), "+xy", "A")
    p = tmp_path / "two.ecxml"
    p.write_bytes(d.xml())
    m = read_ecxml(p)

    fused = build(m)
    placed = place(m)
    assert any("collapse" in str(r) or "thin" in str(r).lower()
               for r in placed.records.get("thin_layers", [])) or \
        placed.records.get("thin_layers"), "the barrier must actually be collapsed, or this proves nothing"
    glue = next(q for q in placed.parts if q.objects[0].name == "glue2")
    thick = glue.box.hi[2] - glue.box.lo[2]
    assert thick == pytest.approx(70.0 * UM, abs=1e-10), (
        f"the placed path built {thick * 1e6:.3f} um where the file's void is 70 um")
    both = [n for n in fused.notes if "glue2" in n] + [n for n in placed.notes if "glue2" in n]
    assert len(both) == 2 and "70 um" in both[0] and "70 um" in both[1], (
        f"one file, one thickness, in both reports: {both}")
    # and the POSITION follows the collapse, because the pad it rests on grew into the barrier
    assert glue.box.lo[2] == pytest.approx(1.0003 * MM, abs=1e-10), (
        "the plate sits on the face the mesh actually has")


# ------------------------- what the audit's completeness critic found, measured on 23 of its own --
def test_two_blockers_that_overlap_in_plan_do_not_have_their_shares_added(tmp_path):
    """The share of the footprint each body covers is its own rectangle ratio, and summing them
    counts the part two bodies BOTH cover twice, so the total stops being the fraction of the plate
    that is covered by anything.

    Measured on the version that summed them: a pad covering 40% of a plate at 70 um and a cap
    covering 40% at 500 um, overlapping each other over 20%, so the union is 60% and neither
    reaches half - but the sum is 0.8, it crossed the bar, and the gap chosen was the FARTHER one.
    The plate came out 500 um where its void is 70 um and replaced **85.8% of a 4 W block**, under
    a note calling 500 um "the thinnest gap that covers half the plate".

    The footprint is cut into the rectangles the candidates' own edges make now, each piece takes
    the nearest gap over it, and the vote is over the BLOCKED area: the open part of a footprint
    faces no solid, so it has no gap to vote with.
    """
    d = _mats(Ecxml("two blockers that overlap in plan", producer="Icepak"))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (22 * MM, 10 * MM, 10 * MM))
    d.block("base", (0, 0, 0), (20 * MM, 8 * MM, 1.0 * MM), "Si")
    d.block("pad", (0, 0, 1.07 * MM), (8 * MM, 8 * MM, 0.5 * MM), "Cu", 4.0)
    d.block("cap", (4 * MM, 0, 1.6 * MM), (8 * MM, 8 * MM, 1.0 * MM), "Al")
    d.plate("die_attach", (0, 0, 1.0 * MM), (20 * MM, 8 * MM, 1.0 * MM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert got["die_attach"]["z"] == (pytest.approx(1.0 * MM, abs=BBOX),
                                      pytest.approx(1.07 * MM, abs=BBOX)), (
        "70 um covers two thirds of the blocked footprint; 500 um covers one third and drives the "
        "plate through the pad")
    assert got["pad"]["v"] == pytest.approx(8 * MM * 8 * MM * 0.5 * MM, rel=1e-6), (
        "the pad dissipates 4 W and must be whole")
    assert "VARIES across its footprint" in _note_about(r, "die_attach")


def test_the_vote_is_over_the_blocked_area_and_not_over_the_whole_plate():
    """The unit behind it. Half of the blocked area, not half of the plate: counting the open part
    in the denominator hands the vote to the FARTHER gap whenever the blockers together cover more
    than half but none covers half on its own."""
    from meshpipeline.cad.ingest.ecxml_build import _gap_against, _Span

    dom = _Box((0.0, 0.0, 0.0), (20.0, 8.0, 10.0))
    foot = _Box((0.0, 0.0, 1.0), (20.0, 8.0, 2.0))
    spans = [_Span(_Box((0.0, 0.0, 1.07), (8.0, 8.0, 1.57)), "pad"),
             _Span(_Box((4.0, 0.0, 1.6), (12.0, 8.0, 2.6)), "cap")]
    g = _gap_against(foot, 2, 1.0, spans, dom, 1e-9)
    assert g.up == pytest.approx(0.07, abs=1e-12) and g.up_by == "pad"
    assert g.spread("up") == (pytest.approx(0.07, abs=1e-12), pytest.approx(0.6, abs=1e-12))
    # the shares as rectangles really do sum past half while the union does not reach it
    assert spans[0].share(foot, 2) == pytest.approx(0.4, abs=1e-12)
    assert spans[1].share(foot, 2) == pytest.approx(0.4, abs=1e-12)


def test_a_plate_most_of_which_is_buried_says_which_share_and_what_the_rest_faces(tmp_path):
    """A body crossing the plane over 51% of a plate still means it cannot be built - one plate is
    one thickness - but the sentence used to say "its plane lies inside X, so there is no gap for
    it on either side", which is false over the other 49%. The measurement that found a real void
    over that part was taken and thrown away.

    The flip is on a knife edge: 0.4 mm of one block's edge moves the plate between fully present
    and fully absent, so the share belongs in the sentence.
    """
    d = _mats(Ecxml("a standoff crossing 51% of the footprint", producer="Icepak"))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (22 * MM, 10 * MM, 10 * MM))
    d.block("standoff", (0, 0, 0.5 * MM), (10.2 * MM, 8 * MM, 1.0 * MM), "Cu", 3.0)
    d.block("pad", (10.2 * MM, 0, 0.4 * MM), (9.8 * MM, 8 * MM, 0.6 * MM), "Si")
    d.block("cap", (10.2 * MM, 0, 1.07 * MM), (9.8 * MM, 8 * MM, 1.0 * MM), "Al")
    d.plate("die_attach", (0, 0, 1.0 * MM), (20 * MM, 8 * MM, 1.0 * MM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert "die_attach" not in got
    why = _note_about(r, "die_attach")
    assert "51% of its footprint lies inside standoff" in why
    assert "the other 49% faces a gap this plate cannot also fill" in why
    assert "one plate is one thickness" in why
    row = next(q for q in r.sidecar["not_built"] if q["name"] == "die_attach")
    assert row["buried_share"] == pytest.approx(0.51, abs=0.005)
    assert got["standoff"]["v"] == pytest.approx(10.2 * MM * 8 * MM * 1.0 * MM, rel=1e-6)


def test_a_plate_wedged_between_two_solids_is_not_told_it_is_inside_one_of_them(tmp_path):
    """The other half of the same sentence. A plate flush between two solids has no room either
    side, which asks the customer for a different correction from a plate buried in one solid, and
    saying its plane "lies inside" the thing resting on it is simply false."""
    d = _mats(Ecxml("a plate wedged between two solids", producer="Icepak"))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (13 * MM, 13 * MM, 13 * MM))
    d.block("base", (0, 0, 0), (W, W, 1.0 * MM), "Si")
    d.block("pad", (0, 0, 1.0 * MM), (W, W, 0.5 * MM), "Cu")
    d.plate("film", (0, 0, 1.0 * MM), (W, W, 1.0 * MM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert "film" not in got
    why = _note_about(r, "film")
    assert "pad is flush against it above and base below" in why
    assert "no room for it on either side" in why
    assert "lies inside" not in why, "nothing is inside anything here"
    assert "Leave a void for it" in str(
        next(q for q in r.sidecar["not_built"] if q["name"] == "film")["why"])
    for name, v in (("base", W * W * 1.0 * MM), ("pad", W * W * 0.5 * MM)):
        assert got[name]["v"] == pytest.approx(v, rel=1e-9), f"{name} must be whole"


def test_two_plates_on_the_two_faces_of_one_void_are_both_refused(tmp_path):
    """A plane ON the far face of my gap is the same number the bounding solid already gave, so it
    is no boundary for me and mine is none for it, and both plates are sized to the WHOLE void.

    Measured: a solder layer and a grease layer declared on the two faces of one 300 um void, both
    with a sentinel. In the fused build the grease won the overlap and the whole solder layer was
    dropped under "objects that take precedence overwrite all of it"; in the PLACED path, which is
    what the mesher meshes, both occupied the same 84 mm3 and the material a cell got was decided
    by paint order. 19x the resistance across a DBC-to-baseplate joint.

    The file does not say how the void divides, so neither does this. Both detect the other
    symmetrically, so the answer does not depend on file order.
    """
    d = _mats(Ecxml("two plates on the two faces of one void", producer="Icepak"))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (22 * MM, 16 * MM, 10 * MM))
    d.block("dbc", (0, 0, 0), (20 * MM, 14 * MM, 1.2 * MM), "Cu")
    d.block("baseplate", (0, 0, 1.5 * MM), (20 * MM, 14 * MM, 2.0 * MM), "Al")
    d.plate("solder", (0, 0, 1.2 * MM), (20 * MM, 14 * MM, 1.0 * MM), "+xy", "B")
    d.plate("grease", (0, 0, 1.5 * MM), (20 * MM, 14 * MM, 1.0 * MM), "+xy", "C")
    r, got = _built(tmp_path, d)
    assert "solder" not in got and "grease" not in got
    for mine, theirs in (("solder", "grease"), ("grease", "solder")):
        why = _note_about(r, mine)
        assert f"It and {theirs} are both declared on a face of the same 300 um gap" in why
        assert "does not say how that gap divides" in why
    assert not [n for n in r.notes if "precedence" in n], (
        f"a precedence race is not the report for this: {r.notes}")


def test_two_plates_that_really_do_partition_a_void_are_still_built(tmp_path):
    """The control for the refusal above, and the distinction it rests on. Two planes 60 um apart
    INSIDE a 100 um void genuinely divide it, and there the other plate's plane IS what bounds my
    gap - `_Gap.by` names it. The refusal is for a rival sitting ON the solid that already bounded
    me, whose plane is the same number the solid gave."""
    d = _mats(Ecxml("two plates that partition a void", producer="Icepak"))
    d.block("floor", (0, 0, 0), (W, W, 1.0 * MM), "Si")
    d.block("ceiling", (0, 0, 1.1 * MM), (W, W, 0.9 * MM), "Si")
    d.plate("lower", (0, 0, 1.00 * MM), (W, W, 1.0 * MM), "+xy", "A")
    d.plate("upper", (0, 0, 1.06 * MM), (W, W, 1.0 * MM), "+xy", "B")
    _r, got = _built(tmp_path, d)
    assert got["lower"]["z"] == (pytest.approx(1.00 * MM, abs=BBOX),
                                 pytest.approx(1.06 * MM, abs=BBOX))
    assert got["upper"]["z"] == (pytest.approx(1.06 * MM, abs=BBOX),
                                 pytest.approx(1.10 * MM, abs=BBOX))


def test_a_plate_with_no_volume_does_not_bound_another_plates_gap(tmp_path):
    """`_plate_planes` is a pre-pass, so it cannot know which plates will become solids - and it
    was emitting a plane for a `solid2dBlock` with no size along its normal, which the same build
    files under "not in the mesh: the air flows through it". An object with no volume anywhere in
    the mesh was setting the thickness of one that has.

    Measured: a true 2D shield foil at 0.680 mm cut a bond line declared in a 160 um void down to
    80 um, and the other 80 um - 7.68 mm3 of a 3.4 W/mK TIM - shipped as air at 131x the
    resistance.
    """
    d = _mats(Ecxml("a baffle bounding a bond line", producer="Icepak"))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (14 * MM, 10 * MM, 5 * MM))
    d.block("carrier", (0, 0, 0), (12 * MM, 8 * MM, 0.6 * MM), "Cu")
    d.block("lid", (0, 0, 0.76 * MM), (12 * MM, 8 * MM, 1.0 * MM), "Al")
    d.plate("shield_foil", (0, 0, 0.68 * MM), (12 * MM, 8 * MM, 0.0), "+xy", "C")
    d.plate("bondline", (0, 0, 0.6 * MM), (12 * MM, 8 * MM, 1.0 * MM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert got["bondline"]["z"] == (pytest.approx(0.6 * MM, abs=BBOX),
                                    pytest.approx(0.76 * MM, abs=BBOX)), (
        "the whole 160 um void is the bond line's; the foil is not in the mesh at all")
    assert got["bondline"]["v"] == pytest.approx(12 * MM * 8 * MM * 0.16 * MM, rel=1e-6)
    assert any(b["name"] == "shield_foil" for b in r.sidecar["baffles"])


def test_a_plates_footprint_is_clipped_to_the_domain_before_its_shares_are_measured(tmp_path):
    """The share was taken over the DECLARED footprint, which is never clipped to the air box,
    while the plate that gets built IS. So a plate most of whose footprint hangs outside the box
    gave every real blocker a minority share, the rule switched off as "mostly facing the domain",
    and the sentinel was kept.

    Measured: a 10 mm plate in a 4 mm air box kept its 1 mm against a 70 um void - 14x - so how
    tightly the customer cropped the box decided whether the gap rule ran at all.
    """
    d = _mats(Ecxml("a plate hanging out of the air box", producer="Icepak"))
    d.domain((0.0, 0.0, 0.0), (4 * MM, 4 * MM, 2 * MM))
    d.block("interposer", (0, 0, 0), (4 * MM, 4 * MM, 0.5 * MM), "Si")
    d.block("die", (0, 0, 0.57 * MM), (4 * MM, 4 * MM, 0.5 * MM), "Si")
    d.plate("c4_underfill", (0, 0, 0.5 * MM), (10 * MM, 10 * MM, 1.0 * MM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert got["c4_underfill"]["z"] == (pytest.approx(0.5 * MM, abs=BBOX),
                                        pytest.approx(0.57 * MM, abs=BBOX))
    assert got["die"]["v"] == pytest.approx(4 * MM * 4 * MM * 0.5 * MM, rel=1e-6), (
        "the die must be whole; the inflated plate was overwriting 90% of it")
    assert "sentinel" in _note_about(r, "c4_underfill")


# ------------------------------- a cylinder swept ACROSS the plate, which the audit found next --
def test_a_rail_lying_across_a_plate_is_measured_by_its_round_underside(tmp_path):
    """The ellipse test was only applied when the cylinder's sweep axis IS the plate's normal. A
    rail or a heat pipe lying ACROSS the plate fell back to plain bbox overlap, and the bbox
    reaches a full radius further down than the round body does, so the gap came out as the
    distance to a corner of air.

    Found by the audit's own adversarial verifier, in a configuration none of my fourteen
    contained, and it reproduced on my code: a 3 mm film declared 1.5 mm up at z = 10, under a
    r = 10 mm rail swept along x whose real underside over that footprint is at z = 12.8586, was
    built 1 mm DOWNWARD - 0.67x its declaration, on the wrong side of its plane - with a note
    saying the rail closed a 1 mm gap. A horizontal rail over a board with bond films is an
    ordinary electronics model.
    """
    d = _mats(Ecxml("a rail lying across a bond film", producer="Icepak"))
    d.domain((-5 * MM, 0, 0), (40 * MM, 40 * MM, 40 * MM))
    d.block("stage", (0, 6 * MM, 7 * MM), (3 * MM, 3 * MM, 2.0 * MM), "Si")      # top at z = 9
    # the rail: swept along x (+yz), circle centre y = 16, z = 20, r = 10, so bbox z 10 .. 30
    d.cylinder("rail", (0, 6 * MM, 10 * MM), (3 * MM, 20 * MM, 20 * MM), "+yz", "Cu")
    d.block("lid", (0, 6 * MM, 11.5 * MM), (3 * MM, 3 * MM, 1.0 * MM), "Si")
    # the film: 3 x 3 mm at z = 10, declared 1.5 mm, which is exactly the gap to the lid
    d.plate("film", (0, 6 * MM, 10 * MM), (3 * MM, 3 * MM, 1.5 * MM), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert got["film"]["z"] == (pytest.approx(10.0 * MM, abs=BBOX),
                                pytest.approx(11.5 * MM, abs=BBOX)), (
        "the rail's BOUNDING BOX touches this plane; its round underside is 2.86 mm above it, and "
        "the real gap is the 1.5 mm to the lid, which the declaration matches exactly")
    assert got["film"]["v"] == pytest.approx(3 * MM * 3 * MM * 1.5 * MM, rel=1e-6)
    assert not [n for n in r.notes if "film" in n and "sentinel" in n], (
        f"the declaration is right, so nothing about it is a sentinel: {r.notes}")


def test_the_reach_of_a_cross_swept_cylinder_is_taken_at_the_nearest_point(tmp_path):
    """The unit behind the case above, so the geometry is not inferred from a build.

    A cylinder swept along `s` reaches furthest along the plate's axis where the footprint comes
    CLOSEST to the ellipse's centre, which is where the body comes closest to the plate. Taking
    the reach there gives the SMALLEST gap under the footprint, which is the same conservative
    direction as the share weighting.
    """
    from meshpipeline.cad.ingest.ecxml_build import _Span

    del tmp_path
    # swept along x, ellipse in (y, z): centre (16, 20), radii (10, 10)
    rail = _Span(_Box((0.0, 6.0, 10.0), (3.0, 26.0, 30.0)), "rail", elliptical=0)
    # a footprint whose nearest y to the centre is 9, so t = 7/10 and k = sqrt(0.51)
    foot = _Box((0.0, 6.0, 0.0), (3.0, 9.0, 10.0))
    lo, hi = rail.extent_along(foot, 2)
    k = math.sqrt(1.0 - 0.49)
    assert lo == pytest.approx(20.0 - 10.0 * k, abs=1e-9)
    assert hi == pytest.approx(20.0 + 10.0 * k, abs=1e-9)
    assert lo == pytest.approx(12.8586, abs=1e-4), "the verifier's own number"
    # a footprint that does not reach the ellipse at all
    far = _Box((0.0, 0.0, 0.0), (3.0, 5.0, 10.0))
    assert not rail.over(far, 2, 0.0)
    # and when the sweep axis IS the plate's axis the bbox extent is exact, because the end faces
    # of a cylinder really are flat and really are at the bbox limits
    post = _Span(_Box((0.0, 0.0, 1.0), (10.0, 10.0, 4.0)), "post", elliptical=2)
    assert post.extent_along(_Box((4.0, 4.0, 0.0), (6.0, 6.0, 1.0)), 2) == (1.0, 4.0)


def test_a_gap_two_bodies_both_cover_does_not_read_as_a_gap_that_varies():
    """A nearer body that covers the WHOLE footprint leaves nothing for a further one to be
    nearest over, so there is no spread to report. Taking the first and last candidate claimed one
    whenever two bodies stacked over one footprint, and the sentence it feeds says a gap "VARIES
    across its footprint, from X to Y" - a measurement, about a spread that does not exist.

    Asserted on the `_Gap` and not on a note, because a declaration that fits is kept and emits no
    note at all, so the note channel cannot see this.
    """
    from meshpipeline.cad.ingest.ecxml_build import _gap_against, _Span

    dom = _Box((0.0, 0.0, 0.0), (10.0, 10.0, 13.0))
    foot = _Box((0.0, 0.0, 1.0), (10.0, 10.0, 1.5))
    spans = [_Span(_Box((0.0, 0.0, 0.0), (10.0, 10.0, 1.0)), "floor"),
             _Span(_Box((0.0, 0.0, 1.5), (10.0, 10.0, 2.0)), "lid"),
             _Span(_Box((0.0, 0.0, 3.0), (10.0, 10.0, 3.5)), "ceiling")]
    g = _gap_against(foot, 2, 1.0, spans, dom, 1e-9)
    assert g.up == pytest.approx(0.5, abs=1e-12) and g.up_by == "lid"
    assert g.spread("up") is None, (
        "the lid is nearer everywhere, so the gap above does not vary; the ceiling is nearest "
        "nowhere")
    # and where the footprints really are side by side, the spread IS reported
    split = [_Span(_Box((0.0, 0.0, 1.5), (5.0, 10.0, 2.0)), "lowlid"),
             _Span(_Box((5.0, 0.0, 3.0), (10.0, 10.0, 3.5)), "highlid")]
    h = _gap_against(foot, 2, 1.0, split, dom, 1e-9)
    assert h.spread("up") == (pytest.approx(0.5, abs=1e-12), pytest.approx(2.0, abs=1e-12))


# ------------------------------------------------- a wall patch's thickness is a claim too --
def test_a_sentinel_on_a_domain_face_is_refused_as_a_thickness(tmp_path):
    """This path returns before the gap rule, because there is no gap outside the domain to
    measure against - so the sentinel cannot be corrected, only refused.

    Measured: a plate declared on the -z face with the authoring tool's 3333 m shipped
    `thickness_m: 3.333e+09 um` of aluminium into the sidecar as a conducting wall, and the
    customer's view said only "-z: walled (wall)" with no warning anywhere. The test is the
    plate's own width - a wall thicker than it is wide is not a wall thickness - so no bar is
    invented and the real file's 50 um on a 50 mm plate is nowhere near it.
    """
    d = _mats(Ecxml("3333 m on a domain face", producer="Icepak"))
    d.domain((0.0, 0.0, 0.0), (W, W, 5.0 * MM))
    d.block("die", (1 * MM, 1 * MM, 1.0 * MM), (2 * MM, 2 * MM, 0.5 * MM), "Si", 2.0)
    d.plate("wall", (0, 0, 0.0), (W, W, 3333.0), "+xy", "Al")
    p = tmp_path / "wall.ecxml"
    p.write_bytes(d.xml())
    r = build(read_ecxml(p))
    row = next(q for q in r.sidecar["patches"] if q["name"] == "wall")
    assert row["thickness_is_usable"] is False
    why = row["why_thickness_is_not_usable"]
    assert "more than the plate is wide" in why and "10 mm" in why
    assert "sentinel" in why
    assert "of a thickness the file does not state" in row["meaning"]
    assert [n for n in r.notes if "wall" in n and "sentinel" in n], (
        f"nothing told the customer: {r.notes}")


def test_a_real_wall_thickness_on_a_domain_face_is_left_alone(tmp_path):
    """The control. A 1 mm wall on a 10 mm plate is a thickness and must not be flagged."""
    d = _mats(Ecxml("a real 1 mm wall", producer="Icepak"))
    d.domain((0.0, 0.0, 0.0), (W, W, 5.0 * MM))
    d.block("die", (1 * MM, 1 * MM, 1.0 * MM), (2 * MM, 2 * MM, 0.5 * MM), "Si", 2.0)
    d.plate("wall", (0, 0, 0.0), (W, W, 1.0 * MM), "+xy", "Al")
    p = tmp_path / "ok.ecxml"
    p.write_bytes(d.xml())
    r = build(read_ecxml(p))
    row = next(q for q in r.sidecar["patches"] if q["name"] == "wall")
    assert row["thickness_is_usable"] is True
    assert "why_thickness_is_not_usable" not in row
    assert row["thickness_m"] == pytest.approx(1.0 * MM, abs=1e-12)


# ------------------------------------------- unmeasured is not unavailable, which I got wrong --
def test_a_plate_that_fits_the_open_side_is_not_pushed_into_the_bounded_one(tmp_path):
    """MY OWN REGRESSION, caught by a differential run over the whole .ecxml_lab corpus.

    `shipped/ducted_board.ecxml` has a 1 mm shield declared at y = 30 mm with 90 mm of domain
    above it and a 16.5 mm bounded gap below. My first rule required a solid on a side before the
    declaration could be said to fit there, so it pushed the shield DOWN into the bounded gap and
    moved it a millimetre. One file in thirty-four, and all ten of my hand-built cases missed it.

    "It fits one side and not the other" has to mean the other side is too SMALL. A side the
    domain closes is unmeasured, not unavailable, and a plate can sit in open air.
    """
    d = _mats(Ecxml("a shield with room above and a bounded gap below", producer="FloTHERM"))
    d.domain((-40 * MM, 0, -50 * MM), (80 * MM, 120 * MM, 100 * MM))
    d.block("board", (-35 * MM, 10.0 * MM, -10 * MM), (30 * MM, 3.5 * MM, 20 * MM), "Si")
    d.plate("shield", (-35 * MM, 30.0 * MM, -10 * MM), (30 * MM, 1.0 * MM, 20 * MM), "+xz", "Al")
    r, got = _built(tmp_path, d)
    # an xz plane is normal to y, so y is the axis the thickness lies along
    assert got["shield"]["y"] == (pytest.approx(30.0 * MM, abs=1e-9),
                                  pytest.approx(31.0 * MM, abs=1e-9)), (
        "the plate's material lies ABOVE its plane: the 90 mm there is room, not an absence")
    assert got["shield"]["v"] == pytest.approx(30 * MM * 20 * MM * 1.0 * MM, rel=1e-6)
    assert "nothing in the model decides which side" in _note_about(r, "shield")


def test_the_signs_side_is_only_abandoned_when_it_cannot_hold_the_plate(tmp_path):
    """The other half of the same mistake. The tie-break used to leave the sign's side whenever it
    was merely UNBOUNDED; it leaves it only when the plate does not fit there and does fit the
    other side."""
    d = _mats(Ecxml("the + side is a solid and the - side is open", producer="Icepak"))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (13 * MM, 13 * MM, 13 * MM))
    # a solid sitting directly ON the plane, so the + side has no room at all
    d.block("lid", (0, 0, 1.0 * MM), (W, W, 2.0 * MM), "Si")
    d.plate("gasket", (0, 0, 1.0 * MM), (W, W, 0.2 * MM), "+xy", "A")
    _r, got = _built(tmp_path, d)
    assert got["gasket"]["z"] == (pytest.approx(0.8 * MM, abs=1e-9),
                                  pytest.approx(1.0 * MM, abs=1e-9)), (
        "the + side is solid, so the plate has to go below even though its sign says above")
    assert got["lid"]["v"] == pytest.approx(W * W * 2.0 * MM, rel=1e-9), "the lid must be whole"


def test_a_plate_with_no_thickness_at_all_is_still_a_baffle(tmp_path):
    """The zero case, kept. A plate the file gives no thickness along its normal is a surface, and
    the six-plane fixture in tests/unit/engines depends on it staying one."""
    d = _mats(Ecxml("a zero-thickness plate", producer="FloTHERM"))
    d.domain((-1 * MM, -1 * MM, -1 * MM), (13 * MM, 13 * MM, 13 * MM))
    d.block("floor", (0, 0, 0), (W, W, 1.0 * MM), "Si")
    d.plate("sheet", (0, 0, 2.0 * MM), (W, W, 0.0), "+xy", "A")
    r, got = _built(tmp_path, d)
    assert "sheet" not in got
    assert any(b["name"] == "sheet" for b in r.sidecar["baffles"])
