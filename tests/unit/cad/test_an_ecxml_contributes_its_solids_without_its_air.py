# An ECXML chip joined onto a plate STEP brought its air with it, and that air is the chip's whole
# solution domain minus its parts - so it landed on top of the plate's own metal and coolant as a
# second fluid region.
#
# MEASURED on the model below (domain 12 x 12 x 6 mm, a 10 x 10 x 0.5 mm die and a 10 x 10 x
# 0.8 mm lid): the full build writes 3 regions, air 734 mm3 of a 864 mm3 domain - 85.0% of the
# file is air. Dropping that air without saying so would hand the next stage a chip that is mostly
# air and let it read as a dense part, so the drop is recorded and measured in the sidecar.
#
# The air is still BUILT and CHECKED. The build's own fill check only proves the solids are the
# file's model by adding the air to them (solids + air == the domain exactly), so skipping the air
# would take that proof away; it is dropped on the way out instead.
from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.unit.cad.ecxml_models import Ecxml

from meshpipeline.cad.ingest.ecxml import EcxmlError
from meshpipeline.cad.ingest.ecxml_build import SIDECAR_SUFFIX, ecxml_to_step

DIE_M3, LID_M3, DOMAIN_M3 = 0.01 * 0.01 * 0.0005, 0.01 * 0.01 * 0.0008, 0.012 * 0.012 * 0.006


def _a_chip(tmp_path: Path) -> Path:
    doc = Ecxml("chip")
    doc.domain((-0.001, -0.001, -0.001), (0.012, 0.012, 0.006))
    doc.material("Silicon", 2330.0, 700.0, 0.9, ("isotropic", 148.0))
    doc.material("Copper", 8960.0, 385.0, 0.3, ("isotropic", 385.0))
    doc.block("Die", (0.0, 0.0, 0.0), (0.01, 0.01, 0.0005), "Silicon", 5.0)
    doc.block("Lid", (0.0, 0.0, 0.001), (0.01, 0.01, 0.0008), "Copper")
    src = tmp_path / "chip.ecxml"
    src.write_bytes(doc.xml())
    return src


def _rows(build, kind: str) -> list[dict]:
    return [r for r in build.sidecar["regions"] if r["type"] == kind]


def _names_in(step: Path) -> list[str]:
    from meshpipeline.cad.regions import components_of

    # `components_of` is THE read of a file's component structure in this product, and it owns the
    # labels: hold the document, or every name goes stale.
    doc, _tool, found, _roots = components_of(step)
    names = sorted(name for _label, name in found)
    assert doc is not None
    return names


def test_the_default_conversion_still_writes_the_air(tmp_path):
    src = _a_chip(tmp_path)
    built, stats = ecxml_to_step(src, tmp_path / "full.step")
    assert built.region_names == ("air", "Die", "Lid")
    assert _names_in(tmp_path / "full.step") == ["Die", "Lid", "air"]
    assert (stats["regions"], stats["fluid_regions"]) == (3, 1)
    assert "air_dropped" not in built.sidecar


def test_solids_only_writes_the_solids_and_no_air(tmp_path):
    src = _a_chip(tmp_path)
    built, stats = ecxml_to_step(src, tmp_path / "solids.step", solids_only=True)
    assert built.region_names == ("Die", "Lid")
    assert _names_in(tmp_path / "solids.step") == ["Die", "Lid"]
    # the count is the solid-typed rows, not len(named): len(named) counted the air too
    assert stats["regions"] == len(_rows(built, "solid")) == 2
    assert stats["fluid_regions"] == 0
    assert not _rows(built, "fluid")


def test_the_solids_written_are_the_solids_the_full_build_measured(tmp_path):
    src = _a_chip(tmp_path)
    full, _ = ecxml_to_step(src, tmp_path / "full.step")
    solids, _ = ecxml_to_step(src, tmp_path / "solids.step", solids_only=True)
    want = {r["name"]: r["volume_m3"] for r in _rows(full, "solid")}
    got = {r["name"]: r["volume_m3"] for r in _rows(solids, "solid")}
    assert got == want
    assert got["Die"] == pytest.approx(DIE_M3, rel=1e-9)
    assert got["Lid"] == pytest.approx(LID_M3, rel=1e-9)


def test_the_air_is_built_and_checked_before_it_is_dropped(tmp_path):
    # The reading that proves the air was built rather than skipped: the air the record carries
    # plus the solids fill the solution domain exactly, which is the build's own fill check.
    src = _a_chip(tmp_path)
    built, _ = ecxml_to_step(src, tmp_path / "solids.step", solids_only=True)
    dropped = built.sidecar["air_dropped"]
    assert dropped["volume_m3"] + dropped["solid_volume_m3"] == pytest.approx(DOMAIN_M3, rel=1e-9)
    assert dropped["domain_volume_m3"] == pytest.approx(DOMAIN_M3, rel=1e-9)
    assert dropped["solid_volume_m3"] == pytest.approx(DIE_M3 + LID_M3, rel=1e-9)


def test_the_dropped_air_is_recorded_with_how_much_of_the_file_it_was(tmp_path):
    src = _a_chip(tmp_path)
    built, _ = ecxml_to_step(src, tmp_path / "solids.step", solids_only=True)
    dropped = built.sidecar["air_dropped"]
    assert [r["name"] for r in dropped["regions"]] == ["air"]
    assert dropped["regions"][0]["volume_m3"] == pytest.approx(DOMAIN_M3 - DIE_M3 - LID_M3,
                                                               rel=1e-9)
    # 85.0% of this file is air: an absence here would read as a dense part
    assert dropped["fraction_of_domain"] == pytest.approx(0.8495370, rel=1e-6)
    assert "overlap" in dropped["why"]
    assert dropped["domain_boundary_patches"] == [f"domain_{a}{e}" for a in "xyz"
                                                  for e in ("min", "max")]
    assert any("No air region" in line for line in built.report)
    assert any("No air region" in line for line in built.notes)


def test_the_sidecar_on_disk_describes_only_what_the_step_holds(tmp_path):
    src = _a_chip(tmp_path)
    dest = tmp_path / "solids.step"
    ecxml_to_step(src, dest, solids_only=True)
    side = json.loads(Path(str(dest) + SIDECAR_SUFFIX).read_text())
    assert [(r["name"], r["type"]) for r in side["regions"]] == [("Die", "solid"), ("Lid", "solid")]
    assert side["air_dropped"]["regions"][0]["name"] == "air"
    assert any("No air region" in line for line in side["build_report"])


def test_a_model_that_is_only_air_is_refused_in_words(tmp_path):
    # A domain with no solid in it: one air region and nothing else. Written as solids only it
    # would be a one-body STEP of nothing, or an empty one.
    doc = Ecxml("air only")
    doc.domain((0.0, 0.0, 0.0), (0.02, 0.02, 0.02))
    doc.monitor("P1", (0.01, 0.01, 0.01))
    src = tmp_path / "air.ecxml"
    src.write_bytes(doc.xml())
    assert ecxml_to_step(src, tmp_path / "air.step")[0].region_names == ("air",)
    dest = tmp_path / "air_solids.step"
    with pytest.raises(EcxmlError, match="holds no solid"):
        ecxml_to_step(src, dest, solids_only=True)
    assert not dest.exists()


def test_a_part_of_the_file_called_air_is_still_written(tmp_path):
    # MEASURED: the fluid name is taken first, so a solid3dBlock called air is renamed air_2 and
    # the air region keeps `air`. Telling solid from fluid by the name instead of by the type the
    # build recorded drops the customer's part and keeps the air.
    doc = Ecxml("a part called air")
    doc.domain((-0.001, -0.001, -0.001), (0.012, 0.012, 0.006))
    doc.material("Silicon", 2330.0, 700.0, 0.9, ("isotropic", 148.0))
    doc.block("air", (0.0, 0.0, 0.0), (0.01, 0.01, 0.0005), "Silicon", 5.0)
    src = tmp_path / "air_part.ecxml"
    src.write_bytes(doc.xml())
    built, stats = ecxml_to_step(src, tmp_path / "solids.step", solids_only=True)
    assert built.region_names == ("air_2",)
    assert _names_in(tmp_path / "solids.step") == ["air_2"]
    assert (stats["regions"], stats["fluid_regions"]) == (1, 0)
    assert [r["name"] for r in built.sidecar["air_dropped"]["regions"]] == ["air"]
