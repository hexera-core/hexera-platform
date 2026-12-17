"""A conjugate audit over a plate: three regions, two interfaces, and two materials.

WHY THIS FILE EXISTS. The conjugate harness was written for two regions and the body-fitted engine
builds three - fluid, chip, solid. Every failure pinned here is SILENT on a three-region mesh: the
run converges, mass balances, the verdict says the mesh held up, and the number behind it is wrong
or absent. That is the only kind worth a test.

Each test says what the two-region code did, because that is what a reader needs to know to see
why the assertion is the shape it is.

cht.py lives in devtools/ and is not importable as a package, so it is loaded by path.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

_CHT = Path(__file__).resolve().parents[3] / "devtools" / "semiconductor" / "cht.py"


def _load():
    spec = importlib.util.spec_from_file_location("_cht_three_regions", _CHT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def cht():
    if not _CHT.is_file():
        pytest.skip(f"no {_CHT}")
    return _load()


#: The patches `splitMeshRegions -cellZonesOnly` leaves on each region of the plate. The fluid's
#: inlet and outlet are named because the acceptance run splits them out of `domain_box` first;
#: everything else is as the engine leaves it.
def block_for(text, patch):
    """The body of one `boundaryField` entry, by patch name.

    Written as a helper rather than a split on the patch name because the entry is indented and
    the name appears in other places in the file - `inlet` is in `pressureInletOutletVelocity`,
    for one - so a plain substring split lands in the wrong place and the assertion then passes
    or fails for the wrong reason.
    """
    key = "    " + patch
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.rstrip() != key:
            continue
        body = []
        for rest in lines[i + 1:]:
            if rest.strip() == "}":
                return chr(10).join(body)
            if rest.strip() != "{":
                body.append(rest)
        break
    seen = [x.strip() for x in lines if x.startswith("    ") and x.strip().isidentifier()]
    raise AssertionError(f"no boundaryField entry for {patch!r}. Entries: {seen!r}")


def plate_patches():
    return {
        "fluid": ["inlet", "outlet", "fluid_to_solid"],
        "solid": ["domain_box", "solid_to_fluid", "solid_to_chip"],
        "chip": ["domain_box", "chip_to_solid"],
    }


def plate_spec(cht, **kw):
    p = plate_patches()
    args = {
        "inlet": "inlet", "outlet": "outlet",
        "heated_face": "domain_box", "heated_region": "chip",
        "inlet_axis": "xmin",
        # The plate's heat in WATTS: 100 W/cm2 over the 2.540349e-3 m2 face the mesh gave it, which
        # is the 2540.3 W the real solve was measured at. The condition imposes the watts now.
        "heat_power": 2540.349,
        "solids": (cht.Solid("solid", cht.COPPER), cht.Solid("chip", cht.SILICON)),
        "region_patches": tuple((r, tuple(v)) for r, v in p.items()),
    }
    args.update(kw)
    return cht.SolveSpec(**args)


def write_plate(cht, tmp_path, spec=None):
    p = plate_patches()
    spec = spec or plate_spec(cht)
    return spec, cht.write_case(
        tmp_path, spec, p["fluid"],
        {"solid": p["solid"], "chip": p["chip"]},
        faces={"inlet": 100, "outlet": 100, "domain_box": 5000,
               "fluid_to_solid": 9000, "solid_to_fluid": 9000,
               "solid_to_chip": 4000, "chip_to_solid": 4000})


# #
# the region nobody solved
# #
def test_every_solid_region_reaches_region_properties(cht):
    # A region present in constant/ and absent from regionProperties is not solved and NOT warned
    # about: the solver steps over it and the heat that should have crossed it goes nowhere. On a
    # plate that silently deletes the die from the thermal path.
    text = cht.region_properties(("solid", "chip"))
    assert "solid       (solid chip)" in text
    assert "fluid       (fluid)" in text


def test_a_mesh_region_the_spec_forgot_is_refused(cht, tmp_path):
    # The two-region write_case took one list and wrote constant/solid/*. Handed a three-region
    # mesh with a two-region spec it would have written the plate and left the die out, which is
    # the failure above.
    spec = plate_spec(cht, solids=(cht.Solid("solid", cht.COPPER),),
                      heated_region="solid", heated_face="domain_box",
                      region_patches=())
    p = plate_patches()
    with pytest.raises(cht.SolveError) as e:
        cht.write_case(tmp_path, spec, p["fluid"], {"solid": p["solid"], "chip": p["chip"]})
    assert "chip" in str(e.value)
    assert "not solved" in str(e.value)


# #
# the interface that became a wall
# #
def test_the_die_to_plate_interface_is_coupled_and_not_an_adiabatic_wall(cht, tmp_path):
    # THE DEFECT: solid_T tested `p == SOLID_TO_FLUID`. That is right for two regions and silently
    # wrong for three - `solid_to_chip` does not match it, falls to the else branch and becomes
    # zeroGradient. The run then converges with the die insulated from the plate it sits in.
    spec, _ = write_plate(cht, tmp_path)
    solid_T = (tmp_path / "0" / "solid" / "T").read_text()
    for patch in ("solid_to_fluid", "solid_to_chip"):
        block = block_for(solid_T, patch)
        assert "turbulentTemperatureRadCoupledMixed" in block, patch
        assert "zeroGradient" not in block, patch
    chip_T = (tmp_path / "0" / "chip" / "T").read_text()
    assert "turbulentTemperatureRadCoupledMixed" in block_for(chip_T, "chip_to_solid")


def test_an_interface_coupled_from_one_side_only_is_refused(cht, tmp_path):
    # A coupled condition with no partner has nothing to read Tnbr from, and the error OpenFOAM
    # gives for it names a field rather than a patch.
    p = plate_patches()
    p["solid"].remove("solid_to_chip")
    spec = plate_spec(cht, region_patches=tuple((r, tuple(v)) for r, v in p.items()))
    with pytest.raises(cht.SolveError) as e:
        cht.write_case(tmp_path, spec, p["fluid"], {"solid": p["solid"], "chip": p["chip"]})
    assert "one side only" in str(e.value)


def test_is_interface_matches_every_neighbour_and_nothing_else(cht):
    assert cht.is_interface("solid_to_chip", "solid")
    assert cht.is_interface("solid_to_fluid", "solid")
    assert not cht.is_interface("domain_box", "solid")
    # Not a patch of THIS region, so not this region's interface.
    assert not cht.is_interface("chip_to_solid", "solid")
    assert cht.neighbour_of("solid_to_chip", "solid") == "chip"


# #
# the watts that were never measured
# #
def test_the_heated_region_gets_its_own_heat_object(cht):
    # wallHeatFlux takes ONE region. With the heat going in through the die, the heated patch is
    # not on the solid's object at all, so the two-region controlDict measured nothing: q_in came
    # back None, every comparison against it was skipped, and the verdict read "the mesh held up"
    # with not one watt accounted for.
    spec = plate_spec(cht)
    text = cht.control_dict(spec)
    assert cht.heat_function("chip") == "heatChip"
    assert "heatChip" in text
    chip = text.split("heatChip")[1].split("}")[0]
    assert "region          chip;" in chip
    assert "chip_to_solid" in chip and "domain_box" in chip
    plate = text.split("heatSolid")[1].split("}")[0]
    assert "solid_to_fluid" in plate and "solid_to_chip" in plate


def test_a_chunk_rewrite_cannot_lose_the_audit(cht):
    # controlDict is rewritten once per chunk and the LAST one is in force when the onEnd objects
    # write. A rewrite without the interfaces would not degrade the audit, it would erase it. The
    # map lives on the spec so no writer can be called without it.
    spec = plate_spec(cht)
    first = cht.control_dict(spec, start=0, end=50)
    last = cht.control_dict(spec, start=150, end=200)
    for text in (first, last):
        assert "heatChip" in text
        assert "region          chip;" in text


def test_q_in_is_read_from_the_region_the_heat_goes_into(cht, tmp_path, monkeypatch):
    spec = plate_spec(cht)
    asked = []

    def fake(root, function, patch):
        asked.append((function, patch))
        return 1000.0

    monkeypatch.setattr(cht, "heat_through", fake)
    monkeypatch.setattr(cht, "dat_value", lambda *a, **k: None)
    monkeypatch.setattr(cht, "read_log", lambda t: (0, {}, None, None, None, None))
    cht.collect(tmp_path, spec, "")
    assert ("heatChip", "domain_box") in asked, asked
    # and both sides of the die interface, which is the second interface the plate has
    assert ("heatChip", "chip_to_solid") in asked, asked
    assert ("heatSolid", "solid_to_chip") in asked, asked


def test_the_second_interface_is_compared_when_there_is_one(cht):
    r = cht.SolveReport()
    r.q_chip_side, r.q_plate_side = 1000.0, 1000.0
    assert r.heat_gap(r.q_chip_side, r.q_plate_side) == 0.0
    r.q_plate_side = 500.0
    assert r.heat_gap(r.q_chip_side, r.q_plate_side) == pytest.approx(0.5)
    # A two-region part has no such interface and must not be judged on a missing one.
    assert cht.SolveReport().q_chip_side is None


# #
# the watts going in, when the heated face is not a wall
# #
def test_the_heated_face_area_is_asked_for(cht):
    # `wallHeatFlux` reports WALL patches only, and the engine leaves the outer boundary as
    # `domain_box` of type `patch`, so the die's heated face is never in that table. Measured: a
    # run that converged, closed its mass balance exactly and closed the heat to 0.00% across both
    # interfaces still came back a FAIL, on "a reading is missing", twice.
    spec = plate_spec(cht)
    text = cht.control_dict(spec)
    assert cht.FN_HEATED_AREA == "heatedArea"
    assert "heatedArea" in text
    block = text.split("heatedArea")[1].split("}")[0]
    assert "region          chip;" in block
    assert "domain_box" in block
    assert "writeArea" in block


def test_q_in_comes_from_the_condition_when_the_solver_will_not_report_it(cht, tmp_path,
                                                                         monkeypatch):
    spec = plate_spec(cht, heat_power=3.0)
    monkeypatch.setattr(cht, "heat_through", lambda *a, **k: None)
    monkeypatch.setattr(cht, "dat_value",
                        lambda ws, fn, col, **k: 1.5e-6 if col == "Area" else None)
    monkeypatch.setattr(cht, "read_log", lambda t: (0, {}, None, None, None, None))
    r = cht.collect(tmp_path, spec, "")
    # the POWER is what was asked for, so Q_in is exact and the area is only reported alongside it
    assert r.heated_area == pytest.approx(1.5e-6)
    assert r.q_in == pytest.approx(3.0)
    assert r.q_in_from_condition is True


def test_a_reported_q_in_is_preferred_over_the_condition(cht, tmp_path, monkeypatch):
    # On a part whose heated face IS a wall, the solver reports it and that reading wins: it is
    # what the solver DID, where the condition is only what was asked for.
    spec = plate_spec(cht)
    monkeypatch.setattr(cht, "heat_through", lambda *a, **k: 7.5)
    monkeypatch.setattr(cht, "dat_value",
                        lambda ws, fn, col, **k: 1.5e-6 if col == "Area" else None)
    monkeypatch.setattr(cht, "read_log", lambda t: (0, {}, None, None, None, None))
    r = cht.collect(tmp_path, spec, "")
    assert r.q_in == pytest.approx(7.5)
    assert r.q_in_from_condition is False


def test_no_reading_keeps_the_reference_and_still_says_nothing_was_compared(cht, tmp_path,
                                                                           monkeypatch):
    # WAS `..._leaves_q_in_missing_rather_than_guessed`, and under a flux that was right: Q_in was
    # `heat_flux * heated_area`, so with neither the solver nor the area reporting there was
    # nothing to put there but a guess. A POWER is known without any measurement, so the reference
    # now survives a run that reported nothing. What must not change is the verdict: the
    # comparisons were never made, and a comparison that could not be made is not one that passed.
    spec = plate_spec(cht)
    monkeypatch.setattr(cht, "heat_through", lambda *a, **k: None)
    monkeypatch.setattr(cht, "dat_value", lambda *a, **k: None)
    monkeypatch.setattr(cht, "read_log", lambda t: (0, {}, None, None, None, None))
    r = cht.collect(tmp_path, spec, "")
    assert r.q_in == pytest.approx(2540.349), "the watts asked for are the reference"
    assert r.q_in_from_condition is True
    assert r.heated_area is None
    # and the comparison is still unmade, because the other three readings are the ones missing
    assert any("could not be compared" in p for p in r.problems)


# #
# the material that was silicon everywhere
# #
def test_the_plate_is_copper_and_the_die_is_silicon(cht, tmp_path):
    # Calling the plate silicon is out by 401 against 148 W/m/K, which in a conjugate problem is
    # most of the resistance between the die and the coolant.
    write_plate(cht, tmp_path)
    plate = (tmp_path / "constant" / "solid" / "thermophysicalProperties").read_text()
    die = (tmp_path / "constant" / "chip" / "thermophysicalProperties").read_text()
    assert "kappa 401.0" in plate and "rho 8960.0" in plate
    assert "kappa 148.0" in die and "rho 2329.0" in die
    assert cht.COPPER.kappa == 401.0
    assert cht.SILICON.kappa == 148.0


def test_the_heated_face_must_be_on_the_region_the_spec_says(cht, tmp_path):
    # domain_box is a patch on the fluid, on the die AND on the plate, because the engine leaves
    # the whole outer boundary as one patch and the split hands each region the faces it owns. A
    # flux written onto the wrong region's domain_box heats the plate's outside instead of the die
    # and still converges.
    spec = plate_spec(cht, heated_region="chip", heated_face="not_a_patch")
    p = plate_patches()
    with pytest.raises(cht.SolveError) as e:
        cht.write_case(tmp_path, spec, p["fluid"], {"solid": p["solid"], "chip": p["chip"]})
    assert "region chip has no such patch" in str(e.value)


def test_a_heated_face_with_no_faces_behind_it_is_still_refused(cht, tmp_path):
    # A fixed flux on no faces integrates to zero watts, so the reference every comparison is
    # taken against is zero and every comparison is vacuous rather than failed. The two-region
    # code checked this; widening must not drop it.
    p = plate_patches()
    spec = plate_spec(cht)
    with pytest.raises(cht.SolveError) as e:
        cht.write_case(tmp_path, spec, p["fluid"], {"solid": p["solid"], "chip": p["chip"]},
                       faces={"inlet": 100, "outlet": 100, "domain_box": 0})
    assert "no faces" in str(e.value)


def test_two_sources_of_truth_for_the_patches_is_refused(cht, tmp_path):
    # If the spec carries a map and the caller hands a different one, the fields get written from
    # the argument and the heat objects from the spec: the audit then measures patches the fields
    # never configured.
    spec = plate_spec(cht)
    p = plate_patches()
    p["fluid"] = ["inlet", "outlet", "fluid_to_solid", "domain_box"]
    with pytest.raises(cht.SolveError) as e:
        cht.write_case(tmp_path, spec, p["fluid"], {"solid": p["solid"], "chip": p["chip"]})
    assert "disagree" in str(e.value)


# #
# and the two-region case must be exactly what it was
# #
def _unit_cell(cht, tmp_path):
    fluid = ["xmin", "xmax", "fluid_to_solid"]
    solid = ["zmin", "solid_to_fluid"]
    # 6.5 W is unit_cell_100um's own figure, from cht.py's header.
    spec = cht.SolveSpec(inlet="xmin", outlet="xmax", heated_face="zmin", heat_power=6.5)
    written = cht.write_case(tmp_path, spec, fluid, solid,
                             faces={"xmin": 10, "xmax": 10, "zmin": 40,
                                    "fluid_to_solid": 80, "solid_to_fluid": 80})
    return spec, written


def test_a_two_region_case_is_written_exactly_as_before(cht, tmp_path):
    # Every run recorded before three regions existed was this shape, and --reuse reads those
    # directories by name. If the widening changed any of it those comparisons stop being
    # comparisons.
    spec, written = _unit_cell(cht, tmp_path)
    assert "solid       (solid)" in (tmp_path / "constant" / "regionProperties").read_text()
    assert (tmp_path / "constant" / "solid" / "thermophysicalProperties").is_file()
    assert "kappa 148.0" in (tmp_path / "constant" / "solid"
                             / "thermophysicalProperties").read_text()
    text = cht.control_dict(spec)
    assert "heatFluid" in text and "heatSolid" in text
    assert "heatChip" not in text
    heat = text.split("heatSolid")[1].split("}")[0]
    assert "solid_to_fluid" in heat and "zmin" in heat
    # the same file set, no more and no fewer
    assert sorted(written) == sorted([
        "constant/regionProperties", "constant/g",
        "constant/fluid/thermophysicalProperties", "constant/fluid/turbulenceProperties",
        "constant/solid/thermophysicalProperties",
        "0/fluid/T", "0/fluid/U", "0/fluid/p_rgh", "0/fluid/p",
        "0/solid/T", "0/solid/p",
        "system/controlDict", "system/fvSchemes", "system/fvSolution",
        "system/fluid/fvSchemes", "system/fluid/fvSolution",
        "system/solid/fvSchemes", "system/solid/fvSolution",
        "system/decomposeParDict", "system/fluid/decomposeParDict",
        "system/solid/decomposeParDict",
    ])


def test_the_default_spec_still_means_one_silicon_solid(cht):
    spec = cht.SolveSpec(inlet="xmin", outlet="xmax")
    assert [s.name for s in spec.solid_regions] == ["solid"]
    assert spec.solid_regions[0].metal.name == "silicon"
    assert spec.heated_region == "solid"
    assert spec.patch_map == {}


def test_a_named_inlet_patch_must_say_which_way_it_points(cht):
    # On a unit cell the inlet IS a block face, so `xmin` says both which patch and which way. On
    # the plate the run cuts `inlet` out of `domain_box` and the name carries no direction. A
    # velocity pointing the wrong way converges to coolant flowing backwards with a plausible
    # temperature rise, because the energy equation does not care which way round the ends are.
    spec = plate_spec(cht, inlet_axis="")
    with pytest.raises(cht.SolveError) as e:
        cht.fluid_U(spec, ["inlet", "outlet", "fluid_to_solid"])
    assert "which way the coolant goes" in str(e.value)
    assert "inlet_axis" in str(e.value)


def test_the_stated_axis_sets_the_sign_and_the_patch_name_does_not(cht):
    spec = plate_spec(cht, inlet_axis="xmin", inlet_velocity=2.5)
    text = cht.fluid_U(spec, ["inlet", "outlet", "fluid_to_solid"])
    block = block_for(text, "inlet")
    # xmin is the low-x face, so INTO the part is +x.
    assert "(2.5 0.0 0.0)" in block, block
    assert "fixedValue" in block
    assert "pressureInletOutletVelocity" in block_for(text, "outlet")


def test_a_unit_cell_inlet_still_needs_no_axis(cht):
    spec = cht.SolveSpec(inlet="xmin", outlet="xmax", inlet_velocity=1.0)
    assert spec.inlet_axis == ""
    block = block_for(cht.fluid_U(spec, ["xmin", "xmax"]), "xmin")
    assert "(1.0 0.0 0.0)" in block


# #
# the heat goes in as WATTS, and the area is an output
# #
def test_the_heated_face_is_given_a_power_and_not_a_flux(cht):
    """`mode flux` imposes q and lets Q_in be q times whatever area the mesh gave the face, so one
    part at two resolutions is handed two different amounts of heat and the coolant's expected rise
    is not a target either can be scored against. The validated three-region template imposes watts
    for exactly this reason, and `heatedArea` reports what flux the watts came out as."""
    spec = plate_spec(cht, heat_power=2.028)
    block = block_for(cht.solid_T(spec, plate_patches()["chip"], "chip"), "domain_box")
    assert "externalWallHeatFluxTemperature" in block, block
    assert "mode            power;" in block, block
    assert "mode            flux" not in block, block
    keys = [ln.split()[0] for ln in block.splitlines() if ln.split()]
    assert "Q" in keys, keys
    assert "q" not in keys, f"a flux entry is still written: {keys}"
    q_line = next(ln for ln in block.splitlines() if ln.split() and ln.split()[0] == "Q")
    assert q_line.split()[1] == "2.028;", q_line


def test_the_power_is_the_watts_asked_for_whatever_area_the_mesh_gave_the_face(
        cht, tmp_path, monkeypatch):
    """Q_in was `heat_flux * heated_area` under `and r.heated_area`, so it needed the area reading
    and came back None without one - which skips every comparison against Q_in and leaves the
    verdict with nothing behind it. A power has no area in it at all."""
    spec = plate_spec(cht, heat_power=3.0)
    monkeypatch.setattr(cht, "heat_through", lambda *a, **k: None)
    monkeypatch.setattr(cht, "dat_value", lambda ws, fn, col, **k: None)
    monkeypatch.setattr(cht, "read_log", lambda t: (0, {}, None, None, None, None))
    r = cht.collect(tmp_path, spec, "")
    assert r.heated_area is None, "this arm only means something with no area reading"
    assert r.q_in == pytest.approx(3.0)
    assert r.q_in_from_condition is True


def test_a_run_with_no_watts_is_refused_before_it_solves(cht, tmp_path):
    """A power has no safe default the way 1e6 W/m2 had one, so an unset one is refused rather
    than solved: zero watts in makes every energy comparison vacuous rather than failed. This is
    also where a caller still thinking in W/m2 lands."""
    with pytest.raises(cht.SolveError) as e:
        write_plate(cht, tmp_path, plate_spec(cht, heat_power=0.0))
    assert "WATTS" in str(e.value), str(e.value)
    assert "vacuous" in str(e.value), str(e.value)


def test_both_coupled_sides_name_no_radiation_and_no_implicit_coupling(cht):
    """Every coupled side says there is no radiation and no implicit coupling, and says it the same
    way on both sides of every interface.

    The entries are the validated template's, and `useImplicit` is the one worth pinning: this
    project has a converged solution destroyed by `coupledEnergyField` + `useImplicit` on record,
    and `false` is the mode every result here was obtained under. The sides are asserted IDENTICAL
    apart from whose thermo computes kappa, because one side gaining an entry the other lacks is
    this file's whole subject.
    """
    spec = plate_spec(cht)
    p = plate_patches()
    fluid = block_for(cht.fluid_T(spec, p["fluid"]), "fluid_to_solid")
    solid = block_for(cht.solid_T(spec, p["solid"], "solid"), "solid_to_fluid")
    chip = block_for(cht.solid_T(spec, p["chip"], "chip"), "chip_to_solid")
    for name, block in (("fluid", fluid), ("solid", solid), ("chip", chip)):
        keys = [ln.split()[0] for ln in block.splitlines() if ln.split()]
        for want in ("qrNbr", "qr", "useImplicit"):
            assert want in keys, f"{name} carries no {want}: {keys}"
        assert "useImplicit     false;" in block, f"{name}: {block}"
        assert "qr              none;" in block, f"{name}: {block}"
        assert "qrNbr           none;" in block, f"{name}: {block}"
    assert fluid.replace("fluidThermo", "_") == solid.replace("solidThermo", "_"), (
        f"the two sides of the coolant interface have drifted apart:\n{fluid}\n---\n{solid}")
    assert solid == chip, f"the plate's two interfaces differ:\n{solid}\n---\n{chip}"
