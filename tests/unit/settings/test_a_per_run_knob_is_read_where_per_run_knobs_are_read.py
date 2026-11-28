# Responsibility: the two per-run layer knobs are read by the approved loader, not by their users.
# Boundaries: the seam only - contracts holds the names, runtime.mesh_invocation holds the read,
#             engines/cfmesh_conjugate/layers holds the validation. What each bound IS belongs to
#             tests/unit/engines/test_the_layer_feature_angle_is_settable and the relaxed-iteration
#             test beside it, which measure the behaviour; this measures where the code lives.
"""`HEXERA_LAYER_FEATURE_ANGLE` and `HEXERA_LAYER_ITER` were read straight out of `os.environ` by
the two modules that wanted them, and `tests/unit/settings/test_product_mode_authority` had been
red because of it since before commit 290bbc82.

THE RULE IS NOT NEW AND NEITHER IS THE ANSWER. `contracts/mesh_execution.parse_cell_budget` wrote
it down for the cell budget, which is the same kind of knob - one the submitting side writes as a
single `-e` and a single instance-metadata key, and the mesher reads:

    "THE READ ITSELF IS NOT HERE, and that is deliberate. This value arrives as a per-run
     container argument, so the module that may reach for it is the one that owns per-run
     container arguments - `runtime.mesh_invocation`, which is named in the settings authority's
     approved loaders for exactly that reason. A contract that read `os.environ` would be a
     production module taking a developer setting straight from the environment, which
     `tests/unit/settings/test_product_mode_authority` refuses by design."

So nothing was invented here: the two knobs simply did not follow the pattern that already
existed, and now they do. THE PARSE STAYED BEHIND, which is the one way these differ from the cell
budget: `parse_cell_budget` is a pure positive-whole-number parse, while an angle is valid on
0..180 because that is what OpenFOAM reads as an angle between two face normals, and an iteration
count must be STRICTLY above `nRelaxedIter` or snappyLayerDriver never selects its relaxed
sub-dictionary. Both are engine knowledge, `contracts/` may not import an engine to hold it, and
each bound is documented beside the measured table that chose it - so only the READ moved.
"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path

from meshpipeline.contracts import mesh_execution as ME
from meshpipeline.engines.cfmesh_conjugate import layers as L
from meshpipeline.runtime import mesh_invocation as MI

SRC = Path(ME.__file__).resolve().parents[1]


def _touches_environ(fn) -> bool:
    """True when this function's own source reads or writes `os.environ` / `os.getenv`."""
    tree = ast.parse(inspect.getsource(fn).lstrip())
    return any(isinstance(n, ast.Attribute) and n.attr in ("environ", "getenv")
               for n in ast.walk(tree))


# ------------------------------------------------------------------ the names
def test_the_two_names_live_beside_the_budget_they_ride_with():
    """One spelling, in the seam both sides share. The submitting adapter and the mesher must be
    able to agree on the variable without either importing the other, which is why the name is
    here and not in the engine."""
    assert ME.LAYER_FEATURE_ANGLE_ENV == "HEXERA_LAYER_FEATURE_ANGLE"
    assert ME.LAYER_ITER_ENV == "HEXERA_LAYER_ITER"
    # beside RETURN_BUDGET_ENV, which is the knob whose docstring states the rule
    assert ME.RETURN_BUDGET_ENV == "HEXERA_RETURN_CELL_BUDGET"


def test_the_engine_still_offers_them_under_their_own_names():
    """A reader looks for the name beside the constant it sets, and the relaxed-iteration test
    reaches for `layers.LAYER_ITER_ENV` directly. Re-exported rather than redefined: two spellings
    of one variable is the defect this arrangement exists to prevent."""
    assert L.LAYER_FEATURE_ANGLE_ENV is ME.LAYER_FEATURE_ANGLE_ENV
    assert L.LAYER_ITER_ENV is ME.LAYER_ITER_ENV
    # and declared, so they are deliberate re-exports and not dead imports
    assert "LAYER_FEATURE_ANGLE_ENV" in L.__all__
    assert "LAYER_ITER_ENV" in L.__all__


def test_the_contract_does_not_parse_what_it_cannot_judge():
    """`contracts/` may not import an engine (tests/unit/architecture/test_layer_direction
    FORBIDDEN), and both bounds are engine knowledge - the iteration clamp is written against
    `N_RELAXED_ITER`. So the contract holds the names and no parse for these two."""
    assert not hasattr(ME, "parse_layer_feature_angle")
    assert not hasattr(ME, "parse_layer_iter")
    text = (SRC / "contracts" / "mesh_execution.py").read_text(encoding="utf-8")
    assert "meshpipeline.engines" not in text, "the contract reached into an engine"


# ------------------------------------------------------------------ the read
def test_the_approved_loader_is_the_one_that_reads_them():
    assert _touches_environ(MI.carried_layer_feature_angle)
    assert _touches_environ(MI.carried_layer_iter)
    # and it is on the authority's approved list under that exact path
    from tests.unit.settings import test_product_mode_authority as AUTH
    assert "runtime/mesh_invocation.py" in AUTH.APPROVED_LOADERS


def test_neither_consumer_reads_the_environment_any_more():
    """THE REGRESSION, stated as the two functions it was in."""
    assert not _touches_environ(L._feature_angle)
    assert not _touches_environ(L._layer_iter)
    gce = (SRC / "adapters" / "mesh_execution" / "gce_vm.py").read_text(encoding="utf-8")
    assert "os.environ" not in gce and "os.getenv" not in gce, (
        "the submitting side still reads the environment directly")
    assert "\nimport os\n" not in gce, (
        "os is imported and no longer used; ruff fails the branch on an unused import")


def test_a_reader_returns_the_value_as_carried_and_empty_when_unset():
    """RAW AND STRIPPED, which is the whole contract of these two: the engine applies its own
    bounds and its own default, so this must not second-guess either. An absent variable is "",
    not None, because that is what the engine's `if not raw` already tested."""
    assert MI.carried_layer_feature_angle({ME.LAYER_FEATURE_ANGLE_ENV: " 150 "}) == "150"
    assert MI.carried_layer_iter({ME.LAYER_ITER_ENV: "6"}) == "6"
    assert MI.carried_layer_feature_angle({}) == ""
    assert MI.carried_layer_iter({}) == ""
    # a value the engine will refuse still comes through untouched - judging it here would put the
    # bound in two places, and the engine's own tests pin what it does with each
    assert MI.carried_layer_feature_angle({ME.LAYER_FEATURE_ANGLE_ENV: "181"}) == "181"
    assert MI.carried_layer_iter({ME.LAYER_ITER_ENV: "banana"}) == "banana"


def test_an_explicit_env_wins_over_the_process_env(monkeypatch):
    """The `env` argument exists so a test can ask without touching the process, exactly as
    `from_environment` and `carried_cell_budget` take one."""
    monkeypatch.setenv(ME.LAYER_FEATURE_ANGLE_ENV, "90")
    assert MI.carried_layer_feature_angle() == "90"
    assert MI.carried_layer_feature_angle({}) == "", "the passed mapping was ignored"


# ------------------------------------------------------------------ nothing moved but the read
def test_the_engine_still_applies_its_own_bounds_and_default(monkeypatch):
    """Proof the move changed no behaviour, on the three values that each bound turns on. The full
    tables are in tests/unit/engines/test_the_layer_feature_angle_is_settable; these three are
    here so a future change to the SEAM cannot pass while quietly altering the knob."""
    import importlib

    def angle_with(value):
        if value is None:
            monkeypatch.delenv(ME.LAYER_FEATURE_ANGLE_ENV, raising=False)
        else:
            monkeypatch.setenv(ME.LAYER_FEATURE_ANGLE_ENV, value)
        return importlib.reload(L).FEATURE_ANGLE

    try:
        assert angle_with(None) == L.FEATURE_ANGLE_DEFAULT == 120
        assert angle_with("150") == 150
        # 0 IS A VALID ANGLE, so the default can only be applied on an absent or unusable value -
        # a falsiness test here would silently turn a chosen 0 into 120.
        assert angle_with("0") == 0
        assert angle_with("181") == 120, "out of range is ignored, not clamped"
    finally:
        monkeypatch.delenv(ME.LAYER_FEATURE_ANGLE_ENV, raising=False)
        importlib.reload(L)


def test_the_submitting_side_forwards_whatever_the_reader_gave_it(monkeypatch):
    """The angle only matters if it reaches the machine. gce_vm puts it on the instance as the
    `layer-feature-angle` metadata key, and the startup script turns that into a `-e`."""
    from meshpipeline.adapters.mesh_execution import gce_vm

    monkeypatch.setenv(ME.LAYER_FEATURE_ANGLE_ENV, "150")
    body = gce_vm.instance_body(
        name="t", zone="us-central1-a", machine="n2-highmem-64", image="img", account="",
        input_uri="gs://b/i", output_uri="gs://b/o", engine="cfmesh_conjugate",
        timeout=600, disk_gb=100)
    meta = {i["key"]: i["value"] for i in body["metadata"]["items"]}
    assert meta["layer-feature-angle"] == "150"
    assert "HEXERA_LAYER_FEATURE_ANGLE" in gce_vm.STARTUP_SCRIPT


def test_an_unset_angle_puts_no_key_on_the_machine(monkeypatch):
    """Absent means absent: the container then sees nothing and the mesher keeps its shipped 120,
    which is the behaviour the knob was built not to disturb."""
    from meshpipeline.adapters.mesh_execution import gce_vm

    monkeypatch.delenv(ME.LAYER_FEATURE_ANGLE_ENV, raising=False)
    body = gce_vm.instance_body(
        name="t", zone="us-central1-a", machine="n2-highmem-64", image="img", account="",
        input_uri="gs://b/i", output_uri="gs://b/o", engine="cfmesh_conjugate",
        timeout=600, disk_gb=100)
    meta = {i["key"]: i["value"] for i in body["metadata"]["items"]}
    assert "layer-feature-angle" not in meta
