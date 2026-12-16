# Responsibility: The baffle recipe is IN THE PRODUCT - the pre-snap faceZone stage, arm q10's snap controls, and preserveFaceZones on the redistribution that already runs.
# Owns: Plan.baffled, dicts.pre_snap_face_zones, the baffled branch of dicts.snappy and dicts.decompose_par, the preSnapZones stage and the pfz redistribution in native, native._BAFFLES, and driver.recipe_for.
# Boundaries: the dictionaries, the stage list and the choice. Running OpenFOAM is the experiment's job; the executed evidence is quoted here as data.
"""Hexera delivered a cold plate billed as body-fitted whose wall is 100.0000% axis-aligned, and
the recipe that fixes it at ZERO extra cells existed only in scratch cases. `git grep` over `src/`
for `createZoneBaffles`, `setsToFaceZone` and `preserveFaceZones` found nothing, so no customer
could reach it.

THE MECHANISM IS ONE DICTIONARY. `dicts.snappy` has always written `faceZone <zone>` under
`refinementSurfaces`, so the zone's NAME was in every delivered mesh and nothing was ever in it -
`faceLabels List<label> 0()`. snappy's `createZoneBaffles` had 0 faces to convert, so all 15 morph
iterations attracted 0 of 0 points and the mesh came out bit-identical. `createZoneBaffles` has NO
dict key (checked against the shipped binary: only the C++ symbols), so the switch is whether the
mesh carries a non-empty faceZone when snappy opens it - which is `topoSetDict.pre` and nothing
else.

MEASURED HERE, 15 Dec 2026, through THIS code: `native.stages` on the delivered plate's own plan
with the domain restricted to the measured window, every dictionary rendered by `dicts`, executed
in the delivered mesh image (sha 1:bd444ec2fa19) AT 8 RANKS - the rank count `native.mesh_ranks`
itself returns. Cases at /home/rehaan/cust/bz/{ctl,baf}.

    arm   Plan.baffled   snap      baffles   cells in/out      interface   offaxis   checkMesh
    ctl   False           4.63 s         0   246,624/246,624   35,541      0.0000%   Mesh OK, 2.9756
    baf   True           43.67 s    35,541   246,624/246,624   35,564     11.1273%   Failed 1, 5.7415

against the same CAD's 31.19% in the baffled patch's own box, read by `measure.offaxis_share`
through `offaxis_pair`. ZERO EXTRA CELLS: cells, faces AND points identical in and out of both arms
(246,624 / 766,016 / 273,456), both conformal by `measure.conformality` - worst centre distance
1.43e-17 m, interface area equal to 1.96e-16 relative. The control arm reproduces the delivered
staircase exactly, `Created 0 baffles` and 0.0000% off-axis.

AND THE REFUSAL IS REPORTED, NOT AVOIDED. `gates.gate_interface_skew` refuses the baffled arm on 7
faces of 35,564 per region (0.0197%) at 5.741512 (fluid) / 5.739837 (solid) against the 4.0 bar.
That is WORSE than the serial scratch arm q10, which refuses at 4.093972 / 4.122611 on 4 faces -
1.393x the maximum and 1.75x the count, measured on dictionaries this code renders byte-identically
to q10's. Nothing here moves a bar.

AND THE 1.393x IS THE RANK COUNT, NOT THE RECIPE, which is now measured rather than inferred. The
same plan through the same stage list at ranks=0 (/home/rehaan/cust/bz/ser, 24 serial stages, snap
236.46 s against the 8-rank arm's 43.67 s, `Created 35541 baffles`, 246,624 cells / 766,016 faces /
273,456 points in and out, conformal with interface area equal to 0.0 relative) comes back at
4.09397225225 (fluid) / 4.12261148536 (solid) on 4 faces - arm q10's numbers to all twelve digits.
So this code IS q10, and what 8 ranks buys is a 5.41x faster snap for a 1.393x worse interface and
three more skew faces. The off-axis share moves the other way, 9.9634% serial against 11.1273% at 8
ranks, so the rank count trades wall quality for wall coverage and the gate sees only one of the
two.
"""
from __future__ import annotations

import pytest

from meshpipeline.engines.bodyfit import dicts, native
from meshpipeline.engines.bodyfit import driver as D
from meshpipeline.engines.bodyfit import runner as R
from meshpipeline.engines.bodyfit.plan import Axis, Box, Plan, plan_for_passages

#: The delivered plate's own plan, the frozen product data of
#: `test_the_castellated_plate_price_is_one_table`, restricted to the measured window - the box
#: /home/rehaan/cust/pcase was built on, 12 x 19 x 8 background cells of the delivered lattice.
WIN = Box("domain", (0.01731963547201989, 0.021610178053, 0.0194087114996893),
          (0.02312348319141761, 0.03598246350882, 0.022608702657927984))
FINE = Box("fine", (0.01780328944863637, 0.021610178053, 0.019808710394469138),
           (0.022639829214801142, 0.0334461778402, 0.022208703763148145))
PLANES = (0.0231101773679, 0.0241101775318, 0.0281461775303, 0.0334461778402)
CHANNEL_M = 98.242214e-6
DEPTH_M = 0.011835999787
ALONG_PITCH_M = 9.99997236949737e-05
PIN = (0.022978386998432666, 0.035728834941958, 0.022488702989494035)
ZONED = (("fluid.stl", "fluid"),)

#: What the two arms came out at, as EXECUTED. The cell count is the window's own and the plan
#: below reproduces it, which is what says these tests describe the mesh that was built.
WINDOW_CELLS = 246_624
BAFFLES = 35_541


def win(baffled: bool) -> Plan:
    return plan_for_passages(WIN, FINE, CHANNEL_M, DEPTH_M, along_pitch_m=ALONG_PITCH_M,
                             depth_planes=PLANES, baffled=baffled)


def chain(baffled: bool, ranks: int = 0):
    return native.stages(win(baffled), solid_zone="solid", inside_solid=PIN, zoned=ZONED,
                         ranks=ranks, depth_planes=PLANES)


def test_the_window_plan_is_the_mesh_that_was_built():
    """Both arms came out at this count, in and out, so the plan here is the executed one."""
    for baffled in (False, True):
        p = win(baffled)
        assert p.total_cells() == WINDOW_CELLS
        assert [b["rows"] for b in p.bands()] == [2, 2, 5, 7, 3]
        assert tuple(a.halvings for a in p.axes) == (6, 0, 2)
        assert p.cells_across(CHANNEL_M) == pytest.approx(13.0, abs=1e-9)


# ------------------------------------------------- 1. the stage, and only when asked ---------
def test_the_pre_snap_stage_runs_before_the_snap_and_only_on_a_baffled_plan():
    """A faceZone filled AFTER the snap is the delivered staircase with extra steps."""
    plain = [s.name for s in chain(False)]
    baffle = [s.name for s in chain(True)]
    assert "preSnapZones" not in plain
    assert baffle == plain[:plain.index("snappyHexMesh")] + ["preSnapZones"] \
        + plain[plain.index("snappyHexMesh"):]
    st = next(s for s in chain(True) if s.name == "preSnapZones")
    assert st.argv == ("topoSet", "-dict", "system/topoSetDict.pre")
    assert st.dict_name == dicts.PRE_SNAP_DICT == "topoSetDict.pre"
    # AND IT IS A DIFFERENT FILE FROM THE POST-SNAP ONE, which still runs: the cell centres move,
    # so the classification the split uses is re-read after the snap.
    assert "topoSetDict.zones" in [s.dict_name for s in chain(True)]


def test_the_pre_snap_dict_carries_the_algebra_that_was_measured():
    """Every action is load-bearing and the orientation set is the one the baffles come back on."""
    txt = dicts.pre_snap_face_zones(ZONED, PIN, want="solid")
    want = [
        "name fluidCells; type cellSet; action new; source surfaceToCell",
        "name fluid; type cellZoneSet; action new; source setToCellZone; set fluidCells",
        "name solidCells; type cellSet; action new; source zoneToCell; zones (fluid)",
        "name solidCells; type cellSet; action invert",
        "name solid; type cellZoneSet; action new; source setToCellZone; set solidCells",
        "name iface_fluid; type faceSet; action new; source cellToFace",
        "name iface_fluid; type faceSet; action subset; source cellToFace",
        "name fluid; type faceZoneSet; action new; source setsToFaceZone",
    ]
    at = -1
    for frag in want:
        nxt = txt.find(frag)
        assert nxt > at, f"{frag!r} is missing or out of order in\n{txt}"
        at = nxt
    # THE INTERSECTION IS THE INTERFACE: fluid's own faces, subset to the solid's. Either `option
    # all` dropped and the set becomes every face of a cell with ANY face on the interface.
    assert txt.count("option all; }") == 2
    # THE CELLSET IS THE ORIENTATION AND NOT A FILTER - a face whose owner is in it is flipped, so
    # the baffles merge back as a conformal pair.
    assert "faceSet iface_fluid; cellSet solidCells;" in txt
    # the containing material is made by complement and may never be zoned from a surface
    with pytest.raises(ValueError, match="complement"):
        dicts.pre_snap_face_zones((("solid.stl", "solid"),), PIN, want="solid")
    with pytest.raises(ValueError, match="at least one"):
        dicts.pre_snap_face_zones((), PIN, want="solid")


# ------------------------------------------------- 2. arm q10's snap controls ----------------
def test_the_baffled_snap_releases_the_brake_and_tightens_the_boundary_skewness():
    """The three numbers that differ from the shipped set, and they come off the PLAN."""
    plain = dicts.snappy(win(False), zoned=ZONED, inside_solid=PIN, castellate=False)
    baf = dicts.snappy(win(True), zoned=ZONED, inside_solid=PIN, castellate=False)
    assert "maxBoundarySkewness 20;" in plain
    assert "minFaceWeight 0.02;" in plain and "minVolRatio 0.01;" in plain
    assert f"maxBoundarySkewness {dicts.BAFFLED_MAX_BOUNDARY_SKEWNESS:g};" in baf
    assert f"minFaceWeight {dicts.BAFFLED_MIN_FACE_WEIGHT:g};" in baf
    assert f"minVolRatio {dicts.BAFFLED_MIN_VOL_RATIO:g};" in baf
    assert (dicts.BAFFLED_MAX_BOUNDARY_SKEWNESS, dicts.BAFFLED_MIN_FACE_WEIGHT,
            dicts.BAFFLED_MIN_VOL_RATIO) == (1, -1, -1)
    # A SNAP THAT MOVES NOTHING PASSES EVERY CONTROL THERE IS, so these only differ where there is
    # something to attract: the two dicts are otherwise the same text.
    assert len(plain.splitlines()) == len(baf.splitlines())


# ------------------------------------------------- 3. the parallel constraint ----------------
def test_the_redistribution_preserves_the_face_zones_or_the_route_is_dead_at_eight_ranks():
    """Without it snappy FOAM-FATALs at meshRefinementBaffles.C:937, measured at 8 ranks."""
    plain = {s.name: s for s in chain(False, ranks=8)}
    baf = {s.name: s for s in chain(True, ranks=8)}
    assert plain["redistributePar"].argv == ("redistributePar", "-overwrite")
    assert plain["redistributePar"].dict_name == ""
    rd = baf["redistributePar"]
    assert rd.argv == ("redistributePar", "-overwrite",
                       "-decomposeParDict", f"system/{native.PRESERVE_ZONES_DICT}")
    assert rd.dict_name == native.PRESERVE_ZONES_DICT == "decomposeParDict.pfz"
    assert "type preserveFaceZones; zones (fluid); enabled true;" in rd.dict_text
    assert "numberOfSubdomains 8;" in rd.dict_text
    # AND NOT ON `decomposePar`, which runs before the zone exists - there is nothing to preserve
    # yet, and naming a zone that is not there is a different failure.
    assert "preserveFaceZones" not in baf["decomposePar"].dict_text
    assert "constraints" not in dicts.decompose_par(8)
    # the pre-snap stage itself runs DECOMPOSED, which is the arrangement that was measured
    assert baf["preSnapZones"].ranks == 8
    assert rd.ranks == 8 and baf["snappyHexMesh"].ranks == 8
    # and the stage order is still ladder -> zone -> redistribute -> snap
    order = [s.name for s in chain(True, ranks=8)]
    assert order.index("preSnapZones") < order.index("redistributePar") \
        < order.index("snappyHexMesh")


# ------------------------------------------------- 4. the two mechanisms are alternatives ----
def test_castellation_and_the_pre_snap_zone_are_refused_together():
    """Castellation BUILDS the faceZone as it cuts, so a pre-filled one is one hexRef8 renumbers."""
    axes = (Axis("x", 1e-4, 0), Axis("y", 1e-4, 0), Axis("z", 1e-4, 0))
    box = Box("domain", (0, 0, 0), (1e-3, 1e-3, 1e-3))
    Plan(domain=box, axes=axes, fine=box, baffled=True)                 # the ladder: fine
    Plan(domain=box, axes=axes, fine=box, surface_levels=3)             # castellated: fine
    with pytest.raises(ValueError, match="pre-snap faceZone AND surface level"):
        Plan(domain=box, axes=axes, fine=box, surface_levels=3, baffled=True)


# ------------------------------------------------- 5. it travels with the plan ---------------
def test_the_recipe_crosses_to_the_mesher_on_the_plan_and_not_beside_it():
    """A plan that crossed without it reaches the mesher with an empty zone - the staircase."""
    class _C:
        plan = win(True)
        across_passage_m = CHANNEL_M
        depth_m = DEPTH_M
        along_pitch_m = ALONG_PITCH_M
        along_axis = 2
        facts: dict = {}

    d = R.plan_to_dict(_C())
    assert d["baffled"] is True
    assert R.plan_from_dict(d).baffled is True
    # and the default is the shipped recipe, so every plan written before this stays the staircase
    assert R.plan_from_dict({k: v for k, v in d.items() if k != "baffled"}).baffled is False


# ------------------------------------------------- 6. what the log says ----------------------
def test_the_baffle_count_is_read_and_a_zero_is_not_silent():
    """`Created 0 baffles` is the delivered staircase and nothing else in that log says so."""
    base = ("Initial mesh : cells:246624  faces:766016  points:273456\n"
            "Created {n} baffles in = 0.14 s\n"
            "Snapped mesh : cells:246624  faces:766016  points:273456\n"
            "Finished meshing with 34 illegal faces (concave, zero area or negative cell "
            "pyramid volume)\n")
    assert native.snappy_verdict(base.format(n=BAFFLES))["baffles"] == BAFFLES
    assert native.snappy_verdict(base.format(n=0))["baffles"] == 0
    # absent is None and not 0: every run before the pre-snap zone existed carries no such line
    assert native.snappy_verdict("Finished meshing without any errors\n")["baffles"] is None
    # AND THE PARALLEL DEATH NAMES ITSELF, so a refusal does not read as a line number
    v = native.snappy_verdict(
        "--> FOAM FATAL ERROR:\nHad 2815 baffles to create but encountered 2667 slave faces "
        "originating from patcheable faces\n")
    assert v["baffle_split"] == (2815, 2667)
    assert not v["finished"] and "preserveFaceZones" in v["why"]


# ------------------------------------------------- 7. the customer can reach it --------------
def test_a_body_fitted_ask_now_takes_the_recipe_that_costs_no_cells():
    """The ask reached castellation at 4.151x the cells; the baffles reach the same wall at 1.000x."""
    levels, baffled, why = D.recipe_for({"request_txt": "the walls must be body-fitted to the CAD"})
    assert (levels, baffled) == (D.DEFAULT_SURFACE_LEVELS, True)
    assert "faceZone" in why and "no extra cell" in why
    # and it says the trade in the same breath, because the gate refuses this mesh
    assert "skewness gate" in why
    # a brief that asked for nothing still gets the shipped ladder and no zone
    assert D.recipe_for({}) == (D.DEFAULT_SURFACE_LEVELS, False,
                                D.surface_levels_for({})[1])
    # the castellated recipe stays REACHABLE - the constant and the plan function are untouched
    assert D.BODY_FITTED_SURFACE_LEVELS == 3
