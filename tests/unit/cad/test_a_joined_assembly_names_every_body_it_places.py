# Responsibility: Verify a joined assembly names every body it places, on BOTH reads that name one - the regions a file reports (which reads the instance) and the body names a part record carries (which reads the product) - and that a name the file itself gives is left alone.
# Boundaries: the parts are written here under tmp_path by the writer whose own names are generic; the first customer's real pair is read only where it sits on the machine that meshed it, and the written fixture stands on its own without it.
"""EVERY BODY A JOIN PLACES HAS A NAME, ON EVERY READ OF IT.

WHY THIS EXISTS. On the conjugate path the region names ARE the delivery contract: a finished
279.3M-cell mesh was once refused outright over one patch being named `wall` instead of
`wall_outer`. The text join named only the PRODUCT, and named every unreadable one of a member the
same string, so on the first customer's pair - ColdPlateAssembly_CLEAN.step and chip.step, 25 bodies
between them - the joined file reported 16 regions: the chip's 19 instances kept the ids its
exporter wrote, "1" to "19", and cad/regions.py drops a name under 2 characters, so nine bodies had
no region at all (measured 2026-11-29).

The written fixture reproduces that path exactly rather than approximately: a compound written by
STEPControl_Writer comes out as an assembly of "Open CASCADE STEP translator ..." products placed by
occurrences numbered "1", "2", "3" - which is how chip.step itself was written. On the shipped code
before the fix it reported ZERO regions for the four bodies it places, and zero regions is a reading
that says "this file distinguishes nothing", not an absence of one.
"""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("OCP.BRepPrimAPI")

from tests import fea_fixtures as fx  # noqa: E402

from meshpipeline.cad import fea_assembly as A  # noqa: E402
from meshpipeline.cad.ingest.assembly_files import Member, can_join_as_text, combine  # noqa: E402
from meshpipeline.cad.regions import regions_of  # noqa: E402
from meshpipeline.cad.scout import read_cad  # noqa: E402

#: The first real customer's pair, where it sits on the machine that meshed it. It is licensed
#: customer CAD and is NOT in the repo, so the written fixture above carries the same proof.
PLATE = Path("/home/rehaan/corintis_in/ColdPlateAssembly_CLEAN.step")
CHIP = Path("/home/rehaan/corintis_work/chip/chip.step")


def _write(shape, path: Path) -> Path:
    """`shape` as a STEP file named only as OpenCASCADE names one: a compound of several solids
    becomes an assembly of generic products placed by numbered occurrences."""
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    Interface_Static.SetCVal_s("write.step.unit", "MM")
    w = STEPControl_Writer()
    w.Transfer(shape, STEPControl_AsIs)
    w.Write(str(path))
    return path


def _pins(tmp_path: Path, name: str = "pins") -> Path:
    """A named plate, and beside it a file of three bodies none of whose names a reader can use."""
    cover = _write(fx._box(0, 0, 0, 30, 10, 2), tmp_path / "cover.step")
    pins = _write(fx._compound(fx._box(0, 0, 2, 2, 2, 4), fx._box(10, 0, 2, 2, 2, 4),
                               fx._box(20, 0, 2, 2, 2, 4)), tmp_path / f"{name}.step")
    members = [Member(cover, "cover"), Member(pins, name)]
    assert can_join_as_text(members)        # the text path: the one that names from the text
    out = tmp_path / "joined.step"
    assert combine(members, out, guarded=False)["method"] == "text"
    return out


def test_every_body_a_joined_assembly_places_is_a_region_of_its_own(tmp_path):
    found = regions_of(_pins(tmp_path))
    assert [n for n in found.names if len(n.strip()) < 2] == []
    assert found.count == 4
    assert sorted(found.names) == ["cover", "pins 1", "pins 2", "pins 3"]


def test_the_name_a_body_is_meshed_under_is_the_name_its_region_is_reported_under(tmp_path):
    # THE TWO READS LOOK AT DIFFERENT FIELDS of the same body: regions_of reads the occurrence that
    # places it, read_body_names prefers the product it is an instance of. Naming one and not the
    # other is how a mesh ships a patch under a name its own review surface never reported.
    out = _pins(tmp_path)
    found = regions_of(out)
    bodies = A.solids(read_cad(out))
    said = A.match_body_names(A.read_body_names(out), bodies)
    assert len(bodies) == 4
    assert sorted(said) == sorted(found.names)


def test_a_file_that_holds_one_body_still_takes_its_name_whole(tmp_path):
    # A number on a lone body would read as the first of several that are not there.
    cover = _write(fx._box(0, 0, 0, 30, 10, 2), tmp_path / "cover.step")
    stud = _write(fx._compound(fx._box(0, 0, 2, 2, 2, 4)), tmp_path / "stud.step")
    out = tmp_path / "joined.step"
    assert combine([Member(cover, "cover"), Member(stud, "stud")], out, guarded=False)["method"] == "text"
    assert sorted(regions_of(out).names) == ["cover", "stud"]


def test_a_name_the_file_gives_a_body_is_not_rewritten(tmp_path):
    # Only a name readable_body_name already rejects is replaced: a join that renamed a part the
    # customer had named would break the very contract this exists to keep.
    plate = _write(fx._box(0, 0, 0, 30, 10, 2), tmp_path / "Top_Lid.step")
    joined = tmp_path / "joined.step"
    combine([Member(plate, "Top_Lid"), Member(_write(fx._box(0, 0, 5, 4, 4, 4),
                                                     tmp_path / "boss.step"), "boss")],
            joined, guarded=False)
    said = A.match_body_names(A.read_body_names(joined), A.solids(read_cad(joined)))
    assert said == ["Top_Lid", "boss"]


@pytest.mark.skipif(not (PLATE.exists() and CHIP.exists()),
                    reason="the customer's own CAD is not on this machine; the written fixture above "
                           "carries the same proof through the same naming path")
def test_the_real_customer_pair_reports_every_one_of_its_twenty_five_bodies(tmp_path):
    out = tmp_path / "plate_and_chip.step"
    assert combine([Member(PLATE, "ColdPlateAssembly_CLEAN"), Member(CHIP, "chip")],
                   out, guarded=False)["method"] == "text"
    found = regions_of(out)
    assert [n for n in found.names if len(n.strip()) < 2] == []
    assert found.count == 25                                  # the plate's 6 bodies, the chip's 19
    assert "Microfluidics_Core:1" in found.names               # the plate names its own; untouched
    assert sorted(n for n in found.names if n.startswith("chip")) == \
        sorted(f"chip {k}" for k in range(1, 20))
