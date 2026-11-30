# Responsibility: A solid2dBlock's thickness is the gap its declared plane sits against, not the sentinel the authoring tool wrote in <size>.
# Owns: the gap rule in ecxml_build._plate and what it does to the stack above and below the plate.
# Boundaries: the thickness rule only; which materials a region ends up with is tests/unit/cad/test_ingest_ecxml.py's business.
"""Icepak writes a SENTINEL in a 2D block's size along its own normal, and we were building it.

The first real customer's chip stack declares two underfill layers as `solid2dBlock`. One is
declared with its true thickness and comes out right. The other carries `<size><z>0.001</z>`,
1 mm, against a gap of 70 um, and the reader took the 1 mm literally and built the slab a
millimetre UPWARD from the interposer's bottom face: straight through the interposer, the
metallization, the second underfill, the dies and 181 um into the TIM.

That is one defect with two consequences, and the second is the worse one.

  The 70 um void is left as AIR. A layer of k_z 16.2 W/mK underfill becomes air at 0.026, so 623x
  the resistance, and the empty void ends up 78.4% of the whole chip stack's through-plane
  resistance.

  535.008 mm3 of the misplaced slab overwrites 60.3% of the TIM, because an embedded solid wins
  (Icepak, JEP181A 4.5.1). The TIM is the chip-to-plate interface, which is the one surface the
  whole conformal-mesh requirement is about.

The existing comment at ecxml_build.py:1108 already records 3333 metres having been seen in that
field, so the sentinel is known. What was missing is that a 2D block's thickness has to be read
off the STACK and not off the declaration.

WHY THE FIXTURE IS NOT CIRCULAR. It declares 0.001 and every assertion is about 7e-05. Two
independent numbers, so the test can only pass if the reader derives the thickness from the gap.
And the 50 um case is in the same fixture, declared at its true thickness, so a reader that simply
stopped believing `<size>` would break it.
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest
from tests.unit.cad.ecxml_models import Ecxml

from meshpipeline.cad.ingest.ecxml import read_ecxml
from meshpipeline.cad.ingest.ecxml_build import (
    _Box,
    _occ_box,
    _volume,
    build,
    solid_regions_of,
)

MM = 1e-03
UM = 1e-06

#: The real stack's planes, in metres. The gap under the interposer is 70 um and the one over the
#: metallization is 50 um, and the customer knew both by heart.
SUBSTRATE_TOP = 5.960 * MM
INTERPOSER_LO = 6.030 * MM
INTERPOSER_HI = 6.090 * MM
METAL_HI = 6.100 * MM
DIE_LO = 6.150 * MM
GAP_70 = INTERPOSER_LO - SUBSTRATE_TOP
GAP_50 = DIE_LO - METAL_HI


def _stack(tmp_path: Path) -> Path:
    """A chip stack with both underfills, one declared truthfully and one with a sentinel.

    Sizes are the real ones. The C4 underfill declares 1 mm along its normal against a 70 um gap,
    which is the pathology; the uBump underfill declares its true 50 um, which must keep working.
    """
    d = Ecxml("a stack with two underfills", producer="Icepak")
    d.material("Substrate", 1900, 1150, 0.9, ("orthotropic", (17.0, 17.0, 0.4)))
    d.material("Silicon (Pure)", 2300, 700, 0.8, ("isotropic", 150.0))
    d.material("Cu-Pure", 8960, 385, 0.3, ("isotropic", 385.0))
    d.material("Interposer UF", 1800, 900, 0.9, ("orthotropic", (0.5, 0.5, 16.2)))
    d.material("AID_UF.1", 1800, 900, 0.9, ("orthotropic", (0.54, 0.54, 24.3)))
    d.material("HCF_25W.mK", 2500, 900, 0.9, ("isotropic", 25.0))

    w, h = 70.0 * MM, 78.6 * MM
    x0, y0 = -w / 2, -h / 2
    # bottom up: substrate, [70 um gap], interposer, metallization, [50 um gap], die, TIM
    d.block("substrate", (x0, y0, 3.900 * MM), (w, h, SUBSTRATE_TOP - 3.900 * MM), "Substrate")
    d.block("interposer", (x0, y0, INTERPOSER_LO), (w, h, INTERPOSER_HI - INTERPOSER_LO),
            "Silicon (Pure)")
    d.block("metallization", (x0, y0, INTERPOSER_HI), (w, h, METAL_HI - INTERPOSER_HI), "Cu-Pure")
    d.block("die", (x0, y0, DIE_LO), (w, h, 699.0 * UM), "Silicon (Pure)")
    d.block("tim", (x0, y0, DIE_LO + 699.0 * UM), (w, h, 300.0 * UM), "HCF_25W.mK")
    # THE PATHOLOGY: 1 mm declared against a 70 um gap, on the plane the gap sits under.
    d.plate("c4_underfill", (x0, y0, INTERPOSER_LO), (w, h, 1.0 * MM), "+xy", "Interposer UF")
    # THE CONTROL: declared at its true thickness, and it must not change.
    d.plate("ubump_underfill", (x0, y0, METAL_HI), (w, h, GAP_50), "+xy", "AID_UF.1")

    p = tmp_path / "stack.ecxml"
    p.write_bytes(d.xml())
    return p


def _band_occupancy(result, z0: float, z1: float) -> dict[str, float]:
    """How much of a z band each built solid fills, in m3, by clipping the real OCC shapes.

    Measured off the BUILT model, never off the declaration: the declaration is what the authoring
    tool wrote and the whole defect is that it is not the geometry.
    """
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common

    dom = result.sidecar["domain"]["box_m"]
    clip = _Box([float(dom["min"][0]), float(dom["min"][1]), z0],
                [float(dom["max"][0]), float(dom["max"][1]), z1])
    box = _occ_box(clip)
    out: dict[str, float] = {}
    for name, shape in solid_regions_of(result):
        cut = BRepAlgoAPI_Common(shape, box)
        cut.Build()
        if not cut.IsDone():
            continue
        v = _volume(cut.Shape())
        if v > clip.volume() * 1e-6:
            out[name] = v
    return out


def _region_volume(result, needle: str) -> float:
    for name, shape in solid_regions_of(result):
        if needle in name:
            return _volume(shape)
    raise AssertionError(f"no built region whose name contains {needle!r}; have "
                         f"{[n for n, _ in solid_regions_of(result)]}")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    path = _stack(tmp_path_factory.mktemp("stack"))
    return build(read_ecxml(path))


def test_the_70um_gap_under_the_interposer_is_filled_by_the_underfill_that_declares_it(built):
    """The defect, stated as the thing the customer cares about: is the void air or is it filled.

    The fixture declares 0.001 for that plate's size. This asserts about 7e-05. The two numbers
    are independent, so this can only pass if the thickness came from the stack.
    """
    band = _band_occupancy(built, SUBSTRATE_TOP, INTERPOSER_LO)
    total = sum(band.values())
    dom = built.sidecar["domain"]["box_m"]
    full = ((float(dom["max"][0]) - float(dom["min"][0]))
            * (float(dom["max"][1]) - float(dom["min"][1])) * GAP_70)
    assert total > 0.99 * full, (
        f"the {GAP_70 * 1e6:.0f} um void is {100 * total / full:.2f}% occupied, so it is air: "
        f"{band}")
    assert any("c4" in n for n in band), (
        f"the void is filled, but not by the underfill that declares it: {band}")


def test_the_underfill_does_not_reach_above_the_plane_it_was_declared_on(built):
    """The second consequence. A 1 mm slab built upward does not merely leave a hole below, it
    eats the TIM above - and the TIM is the chip-to-plate interface."""
    above = _band_occupancy(built, INTERPOSER_LO + 1.0 * UM, DIE_LO + 1.0 * MM)
    assert not any("c4" in n for n in above), (
        f"the C4 underfill reaches above its declared plane at z={INTERPOSER_LO}: {above}")


def test_the_tim_keeps_its_whole_declared_volume(built):
    """The TIM is 70 x 78.6 x 0.3 mm. Nothing may overwrite it."""
    dom = built.sidecar["domain"]["box_m"]
    want = ((float(dom["max"][0]) - float(dom["min"][0]))
            * (float(dom["max"][1]) - float(dom["min"][1])) * 300.0 * UM)
    got = _region_volume(built, "tim")
    assert math.isclose(got, want, rel_tol=1e-6), (
        f"the TIM is built at {got:.6e} m3 against a declared {want:.6e} m3, so "
        f"{100 * (1 - got / want):.1f}% of it was overwritten")


def test_no_note_says_the_underfill_overwrote_the_tim(built):
    bad = [n for n in built.notes if "verwrite" in n and "c4" in n.lower()]
    assert not bad, f"the build still reports the underfill overwriting another solid: {bad}"


def test_the_50um_underfill_that_declares_its_true_thickness_is_unchanged(built):
    """The control, and the reason this is a gap RULE and not a blanket distrust of <size>.

    A reader that simply stopped believing the declaration would break this one, which is correct
    on HEAD and must stay correct.
    """
    band = _band_occupancy(built, METAL_HI, DIE_LO)
    total = sum(band.values())
    dom = built.sidecar["domain"]["box_m"]
    full = ((float(dom["max"][0]) - float(dom["min"][0]))
            * (float(dom["max"][1]) - float(dom["min"][1])) * GAP_50)
    assert total > 0.99 * full, (
        f"the {GAP_50 * 1e6:.0f} um gap is {100 * total / full:.2f}% occupied: {band}")
    assert any("ubump" in n for n in band), (
        f"the 50 um gap is filled, but not by the underfill that declares it: {band}")


# ------------------------------------------------------------------ the real customer file --
#: The first real customer's chip model, where it sits on the machine that reads it. It is licensed
#: customer data and is NOT in the repo, so the written fixture above carries the same proof.
REAL = Path("/home/rehaan/corintis_in/chip.ecxml")


@pytest.fixture(scope="module")
def real_build():
    if not REAL.exists():
        pytest.skip(f"the customer chip model is not on this machine ({REAL})")
    return build(read_ecxml(REAL))


@pytest.mark.skipif(not REAL.exists(), reason="licensed customer data, not in the repo")
def test_the_real_chips_70um_void_is_filled(real_build):
    band = _band_occupancy(real_build, 5.960 * MM, 6.030 * MM)
    assert band, "the real chip's 70 um void is empty, so it is air"
    assert any("Interposer_UF" in n for n in band), (
        f"the real void is filled, but not by Interposer_UF_C4: {sorted(band)}")


def _declared_volume(result, needle: str) -> float:
    """A region's volume as the FILE declares it, from its own object boxes.

    Read it off the object rather than assuming the domain footprint: on this file the TIM is
    49.9 x 59.2354 mm inside a 70 x 78.6154 mm domain, and taking the domain for the footprint
    makes a whole TIM look 46% overwritten.
    """
    for r in result.sidecar["regions"]:
        if needle not in r["name"]:
            continue
        v = 0.0
        for ob in r.get("objects", []):
            b = ob.get("box_m")
            if b:
                v += math.prod(float(b["max"][i]) - float(b["min"][i]) for i in range(3))
        return v
    raise AssertionError(f"no region whose name contains {needle!r}")


@pytest.mark.skipif(not REAL.exists(), reason="licensed customer data, not in the repo")
def test_the_real_chips_tim_is_whole(real_build):
    """The TIM is the chip-to-plate interface, and 60.3% of it was being overwritten."""
    want = _declared_volume(real_build, "TIM_ASIC")
    got = _region_volume(real_build, "TIM_ASIC")
    assert got > 0.999 * want, (
        f"the real TIM is built at {got:.6e} m3 against a declared {want:.6e} m3, so "
        f"{100 * (1 - got / want):.1f}% of it was overwritten")


@pytest.mark.skipif(not REAL.exists(), reason="licensed customer data, not in the repo")
def test_the_real_chips_50um_void_is_still_filled(real_build):
    """This one is correct on HEAD. It is here so a fix cannot trade one void for the other."""
    band = _band_occupancy(real_build, 6.100 * MM, 6.150 * MM)
    assert any("AID_UF" in n for n in band), (
        f"the real 50 um void lost its fill: {sorted(band)}")
