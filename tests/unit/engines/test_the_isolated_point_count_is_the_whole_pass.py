# Responsibility: the isolated-point count the panel is told is the whole pass's, not its first line.
# Owns: layers.read_layer_log's isolated_points_* keys and their reachability to the manifest/panel.
# Boundaries: what the number MEANS for a mesh is layers' own note; this pins only what is published.
"""featureAngle moves this loss between iterations, so iteration 0 alone reads 0 when it is worst.

THE DEFECT THESE PIN, measured through this repo's own parser on four real layer logs:

    run                       published   whole pass   layers shipped
    plate_facts  (fa120)      2,371,211    2,380,817   2.00 of 3
    0ff6f9e5     (fa180)              0    2,288,941   2.25 of 3
    realframes   (fa180)              0    2,339,618   2.25 of 3
    bl8          (fa180)              0      102,280   2.84 of 3

`read_layer_log` parsed EVERY "Number of isolated points extrusion stopped" line into a list and
then published `isolated[0]`. Three of those four runs therefore published 0, including the two
worst, and that zero is quoted in two comment blocks in this repo as evidence that featureAngle
180 fixes the mechanism. Over the whole pass 120 and 180 are 3.9% apart, so it does not.

THE FIGURES BELOW ARE THE REAL PER-ITERATION LISTS, read off those logs with a grep and not
reconstructed, because the thing being pinned is precisely that the first element is
unrepresentative of the rest. (The first version of BL8 here was part-invented to make its sum
reach the measured total; see its own note.)

Each sum is over the iterations that pass actually ran, and all four logs ran ten. The engine
ships LAYER_ITER, so these magnitudes are not what a shipped run prints - the SHAPE is what
matters here, and the shape is that element 0 can be 0 while the pass loses millions.
"""
from __future__ import annotations

import pytest

from meshpipeline.engines.cfmesh_conjugate import layers as L

#: 0ff6f9e5, featureAngle 180: nothing at iteration 0, 2.25M at iteration 1. The run that makes
#: reading element 0 indefensible.
FA180 = [0, 2247689, 4274, 20612, 4782, 3074, 2555, 2302, 2421, 1232]
#: plate_facts, featureAngle 120: almost all of it up front.
FA120 = [2371211, 8833, 141, 122, 170, 64, 60, 60, 84, 72]
#: bl8, featureAngle 180, the run that actually kept its stack (2.84 of 3).
#:
#: READ OFF THE LOG, AND THE FIRST VERSION OF THIS LINE WAS NOT. It said
#: [0, 82412, 4274, 3812, 2740, 2464, 2160, 1832, 1448, 1138]: the first two values real, the rest
#: reconstructed to make the sum reach the measured 102,280, and 4274 lifted from 0ff6f9e5's list
#: rather than this one. The total matched, so every assertion here passed - which is the whole
#: reason a fixture has to be checked against its source and not against itself.
BL8 = [0, 82412, 10590, 5801, 1279, 1044, 683, 165, 217, 89]


def _log(isolated: list[int]) -> str:
    """A layer log carrying one `Number of isolated points extrusion stopped` line per iteration,
    in snappyHexMesh's own wording - which is all `_ISOLATED` reads."""
    out = []
    for i, n in enumerate(isolated):
        out.append(f"Layer addition iteration {i}")
        out.append("displacementMedialAxis : Removing isolated regions ...")
        out.append(f"displacementMedialAxis : Number of isolated points extrusion stopped : {n}")
    return "\n".join(out) + "\n"


@pytest.mark.parametrize("name, iso", [("fa180", FA180), ("fa120", FA120), ("bl8", BL8)])
def test_the_published_count_is_the_whole_pass_and_not_its_first_line(name, iso):
    """The sum, on every one of the three real shapes. This is the assertion that fails today on
    fa180 and bl8, where element 0 is 0 and the pass lost 2,288,941 and 102,280."""
    got = L.read_layer_log(_log(iso))
    assert got["isolated_points_stopped"] == sum(iso), (
        f"{name}: the pass stopped extrusion at {sum(iso):,} isolated points and the panel is "
        f"told {got['isolated_points_stopped']:,}. featureAngle moves this loss between "
        "iterations, so the first line alone reports the best figure on the worst runs.")


def test_the_first_iteration_is_still_available_under_a_name_that_says_so():
    """"How much was lost before any repair ran" is a real question - it was only ever the wrong
    answer to "how much was lost". It keeps its reading under its own name."""
    got = L.read_layer_log(_log(FA180))
    assert got["isolated_points_first_iter"] == 0
    assert got["isolated_points_stopped"] == 2_288_941
    assert got["isolated_points_iterations"] == 10


def test_the_zero_that_was_read_as_a_clean_bill_is_no_longer_published_as_the_count():
    """The specific regression. fa180 published 0 and two comment blocks cited that as evidence
    that 180 fixes the mechanism. Whatever is published must not be 0 on a pass that lost 2.29M."""
    got = L.read_layer_log(_log(FA180))
    assert got["isolated_points_stopped"] != 0, (
        "a pass that stopped extrusion at 2,288,941 points publishes 0 as its count")


def test_a_log_that_says_nothing_about_isolated_points_reads_none_and_not_zero():
    """ABSENT IS NOT ZERO, and at THIS layer the distinction is carried as None rather than by
    dropping the key: `read_layer_log` returns every key it knows about, and it is `measured` that
    drops the empty ones on the way to the manifest. So the contract here is None.

    A 0 would be a measurement of a pass nobody measured - the same fault as publishing iteration
    0's zero as the count, one layer further down.
    """
    got = L.read_layer_log("Extruding 10 out of 20 faces (50%)\n")
    for key in ("isolated_points_stopped", "isolated_points_first_iter",
                "isolated_points_iterations"):
        assert got[key] is None, f"{key} reads {got[key]!r} on a log that never mentioned it"


def test_the_figures_the_manifest_carries_include_all_three():
    """A key computed and published into conjugate_report.json and then read by NOTHING is how the
    previous set of these died: finalize's carry tuple is what reaches the manifest, and a figure
    absent from it cannot be read however correctly it was computed."""
    import inspect

    from meshpipeline.engines.cfmesh_conjugate import finalize as F
    src = inspect.getsource(F)
    for key in ("layer_isolated_points_stopped", "layer_isolated_points_first_iter",
                "layer_isolated_points_iterations"):
        assert f'"{key}"' in src, f"{key} never reaches the manifest, so nothing can read it"


def test_the_panel_payload_carries_all_three():
    """And the second, independent allowlist. `mesh_facts` is a closed set of names; a figure
    absent from it cannot reach the customer however correctly it was computed or carried."""
    from meshpipeline.render import mesh_facts as MF
    for key in ("layer_isolated_points_stopped", "layer_isolated_points_first_iter",
                "layer_isolated_points_iterations"):
        assert key in MF._INT_METRICS, f"{key} is not in the panel's integer allowlist"
