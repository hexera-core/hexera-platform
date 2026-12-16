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
    # the castellated recipe stays BUILT AND PRICED - the constant and the plan function are
    # untouched - but it is no longer REACHABLE from an ask, because the cap below is what makes
    # the baffles the answer. See
    # `test_the_castellated_route_says_why_it_refused_but_no_ask_reaches_it`, which pins the gap.
    assert D.BODY_FITTED_SURFACE_LEVELS == 3
    assert D.surface_levels_for({"request_txt": "the walls must be body-fitted to the CAD"})[0] \
        == D.BODY_FITTED_SURFACE_LEVELS > D.DEFAULT_SURFACE_LEVELS == levels


# ------------------------------------------------- 8. the customer ASK reaches it ------------
def test_the_ask_reaches_the_recipe_and_the_recipe_reaches_the_plan():
    """EVERY other guard in this file passes with `drive` put back to the staircase.

    MEASURED, 15 Dec 2026. Reverting the one line of `driver.drive` that calls `recipe_for` to the
    pre-commit `levels, levels_why = surface_levels_for(...)` with `baffled = False` - so every
    customer ask returns to the delivered staircase - left all 9 tests in this file passing and
    1,980 passing with 0 failed across all 82 bodyfit-touching test files under `tests/unit`. The
    dictionaries, the stage list, the redistribution, the crossing and the choice were each
    guarded; the one line that makes the recipe REACHABLE was not. That is the third time in this
    engine that a recipe existed in `src/` that no customer ask could get to, so the guard is on
    the reachability and not on another piece of the mechanism.

    Read off the source, because the behavioural route through `drive` is a CAD read, a fence, an
    executor and a machine decision, and none of them is what this is about.
    """
    import ast
    import inspect

    fn = next((n for n in ast.walk(ast.parse(inspect.getsource(D)))
               if isinstance(n, ast.AsyncFunctionDef | ast.FunctionDef) and n.name == "drive"),
              None)
    assert fn is not None, "driver.drive is gone - this file no longer knows what it is guarding"

    # ONE: the customer entry point asks WHICH recipe, with the state, the workspace and the
    # surface - the three arguments that make the choice a measurement and not a keyword search.
    chosen = next((n for n in ast.walk(fn)
                   if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
                   and ast.unparse(n.value.func).endswith("recipe_for")), None)
    assert chosen is not None, (
        "drive() does not call recipe_for, so a body-fitted ask reaches the mesher with its "
        "interface faceZone declared and EMPTY - snappy exits 0, reports the same cells in and "
        "out, and the customer is billed for the staircase that caused all of this")
    assert len(chosen.value.args) >= 3, (
        f"the coolant surface is not passed to the choice: {ast.unparse(chosen.value)}")

    # TWO: and the answer REACHES the plan. A choice whose value never gets to `compose` is the
    # same defect one line further on.
    bound = {n.id for n in ast.walk(chosen.targets[0]) if isinstance(n, ast.Name)}
    # `compose` is dispatched to a thread, so it is an ARGUMENT of the call that carries the
    # keyword, not the callee - the keyword is what matters either way.
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
             and "compose" in ast.unparse(n)
             and any(k.arg == "baffled" for k in n.keywords)]
    assert calls, "nothing in drive() composes a plan with a baffled= of any kind"
    for c in calls:
        kw = next(k for k in c.keywords if k.arg == "baffled")
        assert isinstance(kw.value, ast.Name) and kw.value.id in bound, (
            f"compose is given baffled={ast.unparse(kw.value)}, which recipe_for did not decide")

    # THREE: and nothing in drive() pins it to a literal, which is exactly what the revert wrote.
    pinned = [n for n in ast.walk(fn) if isinstance(n, ast.Assign)
              and isinstance(n.value, ast.Constant)
              and any(isinstance(t, ast.Name) and t.id == "baffled" for t in n.targets)]
    assert not pinned, (
        "drive() assigns `baffled` a literal, so the answer from recipe_for is discarded and "
        "every customer ask gets the pre-commit staircase")


# ------------------------------------------------- 9. the plan's bytes are its identity ------
def test_a_plan_that_is_not_baffled_renders_the_identity_bytes_it_always_did():
    """`bodyfit_plan.json` is the case's IDENTITY, not only its instructions.

    `spec.py` lists it in `RunPolicy.required_files`, so its bytes feed
    `rerun_guard.case_digest` and `native_submission.workspace_digest`. MEASURED on the delivered
    10 Dec plate's own plan file (3,535 B, which `write_plan` reproduces byte for byte): writing
    `"baffled": false` on it moves its sha256 from ccc328c0babb2513... to 3cf594517acd62a7..., and
    the payload digest with it - for a value `plan_from_dict` already defaults to when the key is
    absent, so the mesher rebuilds the identical Plan either way.

    WHAT A MOVED DIGEST COSTS IS A FINISHED MESH, which is why this is pinned rather than argued.
    `native_submission` asks `prior_identical_operations` whether an earlier GENERATION already
    meshed this payload_digest and left the result in the exchange. That row lives in the database,
    so it outlives the worker, the restart and the deploy; the rerun ledger beside it is
    in-process and does not. Job 93e92d71 meshed one cold plate twice for 2 h 32 min each because
    that match failed once already.

    A baffled plan DOES carry the key, because no tree that predates this recipe could have
    written one, so there is nothing earlier for it to be matched against.
    """
    from meshpipeline.engines.bodyfit import spec as S

    class _C:
        across_passage_m = CHANNEL_M
        depth_m = DEPTH_M
        along_pitch_m = ALONG_PITCH_M
        along_axis = 2
        facts: dict = {}

        def __init__(self, baffled: bool) -> None:
            self.plan = win(baffled)

    off = R.plan_to_dict(_C(False))
    assert "baffled" not in off, (
        "a plan that is not baffled writes a key no earlier plan had, which moves the payload "
        "digest of every job in flight across a deploy and stops an earlier generation's finished "
        "mesh from being matched")
    assert R.plan_from_dict(off).baffled is False
    assert R.plan_to_dict(_C(True))["baffled"] is True

    # AND THE LINK IS NOT INCIDENTAL: the plan file is a required member, which is what puts it in
    # the digest at all. If it ever stops being one, this guard is measuring nothing.
    assert R.PLAN_NAME in S.SPEC.run_policy.required_files


# ------------------------------------------------- 10. the prose names its arm ---------------
#: WHAT THE ARMS ACTUALLY CAME OUT AT, re-measured 15 Dec 2026 through the product's own
#: instruments and quoted here as the data these docstrings have to agree with. Cells are nCells
#: off `constant/<region>/polyMesh/owner`; the interface, the conformality and the wall position
#: are `measure.conformality` and `measure.wall_position_error` over the WHOLE `fluid_to_solid`
#: patch with band=None; the skewness is each arm's own `log.checkMesh.<region>`.
#:
#:   arm                         fluid     solid   iface  worst centre   aw mean   p95      median
#:   rbz/ctl  control, staircase  144,938  101,686  35,541  1.3877788e-17  17.811um 39.937um 3.8e-14
#:   rbz/baf  8 ranks, this code  144,955  101,669  35,564  1.4304896e-17   8.555um 11.925um 1.1e-13
#:   rbz/rser serial, this code   144,950  101,674  35,549  1.5122969e-17   8.312um 11.304um 1.6e-13
#:   q10      serial scratch      144,938  101,686  35,541  1.9002944e-17   8.873um 11.351um 3.6e-13
#:   pB       both brakes KEPT    144,938  101,686  35,541  1.3877788e-17  12.241um 22.707um 7.1e-10
#:
#: THE MEDIAN IS NOT THE FIGURE TO QUOTE and that is the correction these guards exist for: it is
#: sub-nanometre on every arm and reads the STAIRCASE as the better wall, because the axis-parallel
#: majority of this patch sits exactly on the CAD whatever the snap does.
MEASURED_PROSE = (
    # the wall-position pair, per arm, where each file quotes it
    ("plan.py", "8.555 um"), ("plan.py", "17.811 um"), ("plan.py", "11.925 um"),
    ("driver.py", "8.555 um"), ("driver.py", "17.811 um"), ("driver.py", "11.925 um"),
    ("dicts.py", "8.873 um"), ("dicts.py", "17.811 um"), ("dicts.py", "11.351 um"),
    # the split, which is the 8-rank arm's and not the control's
    ("plan.py", "144,955"), ("plan.py", "101,669"), ("plan.py", "35,564"),
    ("driver.py", "144,955"), ("driver.py", "101,669"), ("driver.py", "35,564"),
    ("dicts.py", "144,955"), ("dicts.py", "101,669"), ("dicts.py", "35,564"),
    # and the conformality, which was pB's pair in all three
    ("plan.py", "1.4304896e-17"), ("driver.py", "1.4304896e-17"), ("dicts.py", "1.4304896e-17"),
)


def test_every_wall_position_and_split_in_the_prose_is_the_arm_the_code_builds():
    """Three product files stated the CONTROL's split as the baffled arm's, and a wall-position
    pair that no population of that patch reproduces.

    WHAT WAS THERE: "144,938 fluid + 101,686 solid either way", "a 35,541-face interface",
    "conformal to 1.387779e-17 m, interface area equal to 1.95e-16 relative" and "the median wetted
    face 0.068 um from the CAD against the staircase's 3.057 um". The first three are
    /home/rehaan/cust/rbz/ctl's and pB's readings; the fourth is reproducible on nothing. The test
    file beside them already carried ctl 35,541 and baf 35,564, so the docstrings contradicted the
    test in the same directory.

    This reads the SOURCE and not a docstring, because two of the three sites are `#:` field
    comments, which is where the figure a customer-facing choice cites actually lives.
    """
    import inspect

    from meshpipeline.engines.bodyfit import plan as PLN

    src = {"plan.py": inspect.getsource(PLN), "driver.py": inspect.getsource(D),
           "dicts.py": inspect.getsource(dicts)}
    for name, figure in MEASURED_PROSE:
        assert figure in src[name], (
            f"{name} no longer quotes {figure}, which is what the arm this code builds measured - "
            f"see MEASURED_PROSE above for the whole table and the instrument")

    # AND THE INSTRUMENT AND POPULATION ARE NAMED WHEREVER THE DISTANCE IS, because the refuted
    # pair was wrong precisely by being a median of an unnamed population.
    for name in ("plan.py", "driver.py", "dicts.py"):
        assert "wall_position_error" in src[name] and "area-weighted" in src[name].lower(), (
            f"{name} quotes a wall distance without naming the instrument that read it or the "
            f"fact that it is an area integral, which is how the 45x claim survived")


def test_the_released_brakes_are_justified_by_the_skew_and_not_by_a_stall():
    """`dicts` said the shipped brakes make "the arm that keeps them stalls with the wall still on
    the lattice". The author's own arm refutes it.

    /home/rehaan/cust/pB IS this recipe with `minVolRatio 0.01` and `minFaceWeight 0.02` KEPT, and
    it does not stall: the same 15 morph iterations, the same `Created 35541 baffles`, 13.1007% of
    its wetted area off-axis against q10's 10.5317% - FURTHER off the lattice, not stuck on it -
    and a median wetted face moved to 7.1e-10 m where q10 sits at 3.6e-13 m.

    What the brakes cost is QUALITY: checkMesh reads max skewness 9.36809678313 (fluid) /
    9.57719520843 (solid) on 507 / 461 highly skew faces against q10's 4.09397225225 /
    4.12261148536 on FOUR faces each. The constants are right; the reason given for them was not,
    and a false mechanism is what gets a constant moved by the next person who tests it.
    """
    import inspect

    src = inspect.getsource(dicts)
    assert (dicts.BAFFLED_MIN_VOL_RATIO, dicts.BAFFLED_MIN_FACE_WEIGHT) == (-1, -1)
    for figure in ("9.36809678313", "9.57719520843", "507", "461", "13.1007", "10.5317"):
        assert figure in src, (
            f"the justification for releasing the brakes no longer carries {figure} - the measured "
            f"cost is the skew count on arm pB, not a stall that arm disproves")
    assert "does not stall" in src, (
        "the refuted mechanism is not marked as refuted, so the next reader meets it as a fact")


# ------------------------------------------------- 11. the refusal names BOTH gates ---------
def test_the_refusal_this_recipe_earns_names_both_gates_and_not_the_rank_count():
    """`recipe_for` said "the refusal is the RANK COUNT's and not the recipe's". Its own serial arm
    refutes that, and the gate that actually decides is not the one it named.

    MEASURED 15 Dec 2026 off each arm's own `log.checkMesh.<region>`: at the 8 ranks
    `native.mesh_ranks` returns (/home/rehaan/cust/rbz/baf) the interface reads 5.74151166835 /
    5.73983714137, 1.4353779x checkMesh's hard 4.0; SERIALLY (/home/rehaan/cust/rbz/rser) it reads
    4.09397225225 / 4.12261148536, which is still 1.0234931x the same bar and still `Failed 1 mesh
    checks.` on both regions. No rank count clears it - serial clears it by less.

    AND THE BAR THAT DECIDES IS `gates.ANGLE_RETENTION`, 80% against the family's best 36.6623%
    (`preflight.BAFFLED_KEPT_BEST`, the fine box's own depth band, which is the band a real run
    measures in) and 19.1074% for the only arm checkMesh passes. `preflight.check_plan` refuses a
    baffled plan on both gates BEFORE a mesher starts, so the `why` this function returns never
    reaches `runner.write_plan` and no plate is meshed for 5.00 h to earn the refusal.
    """
    import inspect

    from meshpipeline.engines.bodyfit import gates as G
    from meshpipeline.engines.bodyfit import preflight as PF

    src = inspect.getsource(D)
    assert "THE RANK COUNT MOVES THE MARGIN, NOT THE VERDICT" in src, (
        "the refuted mechanism is unmarked again - `recipe_for` is back to stating that the "
        "refusal is the rank count's. The serial arm is refused by the same bar at "
        "4.09397225225 against 4.0, so the rank count moves the margin and not the verdict")
    for figure in ("1.0234931x", "1.4353779x", "4.09397225225", "36.6623"):
        assert figure in src, (
            f"the two-arm margin no longer carries {figure}, which is what says the recipe and not "
            f"the rank count is what the gate refuses")

    # the ask's own sentence names the gate that DECIDES, not only the one nearer to passing
    _, baffled, why = D.recipe_for({"request_txt": "the walls must be body-fitted to the CAD"})
    assert baffled is True
    assert "80%" in why and "skewness gate" in why, (
        "the customer-facing choice names one of the two gates that refuse this recipe and not "
        "the one that is 2.18x away")

    # and it is refused BEFORE a mesher, which is what makes that sentence a warning and not a bill
    assert PF.refuse_for_wall_fit(win(True)), "a baffled plan is no longer refused in the preflight"
    assert not PF.refuse_for_wall_fit(win(False)), "the shipped ladder is not this ask"
    assert PF.BAFFLED_KEPT_BEST < G.ANGLE_RETENTION
