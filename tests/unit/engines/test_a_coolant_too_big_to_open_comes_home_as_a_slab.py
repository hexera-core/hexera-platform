"""A coolant interior too big to open comes home as a slab of itself, not as nothing.

THE DEFECT THIS CLOSES. This engine declares `review_requires_the_interior=True`, and says why in
its own words: "a run with no volume and no cut has not produced reviewable evidence ... so the
region obligation stands". It then published, as its only interior, the whole coolant region's
`internal.vtu`. Measured bytes a cell for a real plate interior is 113.52
(cfmesh_conjugate/native.py:809: 10,366,611,525 B over 91,323,244 cells), and this route's own
coolant is 48.7M cells of a 61.5M mesh - about 5.15 GiB. `render_adapter` declines any volume over
VOLUME_READ_CEILING_BYTES, 1.20 GiB, so `build_backend` set volume=None; the cuts are hardcoded
empty on every path; `expand_region_targets` needs one or the other and so returned nothing, while
`expected_target_obligations` still demanded a region inspection for each of the five.

So a delivery that finished, passed every gate, and put its wall 0.000407 um from the CAD ended as
reviewer_evidence_missing before the model was asked a single question - and the one property this
engine exists to deliver was invisible from outside, by the engine's own argument.

A slab fixes it at the only place it can be fixed: where the mesh and the memory are. The cut is
made with pyvista rather than subsetMesh because the file is already on the disk of a machine
with hundreds of gigabytes, a read runs at about 250 MB/s and a clip is one call. The reason this
note USED to give - that `foamToVTK`'s serial form takes no `-region`, so `VOLUME_ARGV` had to
carry `-allRegions` - was refuted by probing the deployed image: the flag is there and `VOLUME_ARGV`
now carries `-region`.
"""
from __future__ import annotations

import sys
import types

import pytest

import meshpipeline.engines.bodyfit.review_aids as RA

#: The measured figures the whole argument rests on, named so a reader can check the arithmetic.
PLATE_COOLANT_CELLS = 48_700_000
MEASURED_BYTES_PER_CELL = 113.52


class _Mesh:
    def __init__(self, cells, bounds, *, child_cells=None):
        self.n_cells = cells
        self.bounds = bounds
        self._child_cells = cells // 8 if child_cells is None else child_cells
        self.clipped_with = None
        self.crinkled = None
        self.saved_to = None

    def clip_box(self, box, invert=False, crinkle=False):
        #: recorded separately so the existing (box, invert) assertions keep their shape
        self.clipped_with = (list(box), invert)
        self.crinkled = bool(crinkle)
        kid = _Mesh(self._child_cells, tuple(box))
        kid.parent = self
        self.kid = kid
        return kid

    def save(self, path):
        self.saved_to = path
        with open(path, "wb") as fh:
            fh.write(b"x" * max(1, self.n_cells))


def _fake_pv(mesh, *, blow_up=False):
    """A stand-in for `sandbox.backend`, which imports pyvista at module level."""
    mod = types.ModuleType("meshpipeline.sandbox.backend")

    class _PV:
        @staticmethod
        def read(path):
            if blow_up:
                raise RuntimeError("the reader fell over")
            mesh.read_from = path
            return mesh

    mod.pv = _PV
    return mod


@pytest.fixture()
def staged(tmp_path, monkeypatch):
    """A workspace with an exported interior on disk, and `out` as `_volume` leaves it."""
    def go(*, bytes_on_disk, cells=4_000_000, bounds=(0.0, 0.1, 0.0, 0.004, 0.0, 0.001),
           thin_axis=2, child_cells=None, blow_up=False, bbox=None):
        vol = "VTK/fluid/case_0/internal.vtu"
        p = tmp_path / vol
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"v")
        mesh = _Mesh(cells, bounds, child_cells=child_cells)
        monkeypatch.setitem(sys.modules, "meshpipeline.sandbox.backend",
                            _fake_pv(mesh, blow_up=blow_up))
        out = {"volume": vol, "volume_bytes": int(bytes_on_disk), "bbox": bbox}
        RA._slab(tmp_path, out, thin_axis=thin_axis)
        return out, mesh, tmp_path
    return go


def test_the_plate_interior_really_is_past_the_ceiling():
    """The control for the whole file: without this, nothing below is worth fixing."""
    from meshpipeline.sandbox.render_adapter import VOLUME_READ_CEILING_BYTES

    estimate = PLATE_COOLANT_CELLS * MEASURED_BYTES_PER_CELL
    assert estimate > VOLUME_READ_CEILING_BYTES * 4, (
        f"{estimate:,.0f} B against a {VOLUME_READ_CEILING_BYTES:,} B ceiling")
    assert abs(RA.INTERNAL_BYTES_PER_CELL - MEASURED_BYTES_PER_CELL) < 0.01


def test_the_budget_sits_under_the_home_sides_own_ceiling():
    from meshpipeline.sandbox.render_adapter import VOLUME_READ_CEILING_BYTES

    assert 0.0 < RA.SLAB_FILL < 1.0
    assert RA._slab_budget_bytes() < VOLUME_READ_CEILING_BYTES, (
        "a slab aimed at the ceiling is a slab that may land over it")


def test_an_interior_the_worker_can_open_is_published_untouched(staged):
    out, mesh, _ws = staged(bytes_on_disk=10 * 1024 ** 2)
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu"
    assert "volume_is_slab" not in out and "volume_full" not in out
    assert mesh.clipped_with is None, "a volume under the ceiling was cut for no reason"


def test_an_interior_past_the_ceiling_is_replaced_by_a_slab_of_itself(staged):
    out, mesh, ws = staged(bytes_on_disk=5_528_209_020, cells=48_700_000, child_cells=7_000_000)
    assert out["volume_is_slab"] is True
    assert out["volume"] == RA.SLAB_DIR + "/internal.vtu"
    assert (ws / out["volume"]).is_file(), "the published path is not a file"
    assert out["volume_bytes"] == (ws / out["volume"]).stat().st_size
    assert out["volume_slab_cells"] == 7_000_000
    assert mesh.clipped_with is not None and mesh.clipped_with[1] is False, (
        "clip_box must keep what is INSIDE the box")


def test_the_whole_interior_stays_named_and_its_size_stays_stated(staged):
    out, _m, _ws = staged(bytes_on_disk=5_528_209_020)
    assert out["volume_full"] == "VTK/fluid/case_0/internal.vtu"
    assert out["volume_full_bytes"] == 5_528_209_020
    assert "5,528,209,020" in out["volume_why"], out["volume_why"]


def test_the_slab_is_thin_along_the_axis_it_was_handed_and_no_other(staged):
    bounds = (0.0, 0.1, 0.0, 0.004, 0.0, 0.001)
    out, mesh, _ws = staged(bytes_on_disk=5_528_209_020, bounds=bounds, thin_axis=0)
    box, _inv = mesh.clipped_with
    assert out["volume_slab_axis"] == 0
    # the thin axis came in
    assert box[1] - box[0] < bounds[1] - bounds[0]
    # and the other two are untouched, so the cut spans the whole channel array
    assert (box[2], box[3]) == (bounds[2], bounds[3])
    assert (box[4], box[5]) == (bounds[4], bounds[5])
    # ...centred, so it crosses the part rather than clipping an end off it
    assert abs(((box[0] + box[1]) / 2) - ((bounds[0] + bounds[1]) / 2)) < 1e-12


def test_the_axis_falls_back_to_the_longest_extent_and_says_which_it_did(staged):
    out, mesh, _ws = staged(bytes_on_disk=5_528_209_020, thin_axis=None,
                            bbox={"lo": [0, 0, 0], "hi": [0.1, 0.004, 0.001]})
    assert out["volume_slab_axis"] == 0
    assert "longest extent" in out["volume_slab_axis_why"]
    assert "no streamwise axis was passed in" in out["volume_slab_axis_why"]


def test_a_slab_that_came_back_empty_is_said_and_nothing_is_swapped_in(staged):
    out, _m, _ws = staged(bytes_on_disk=5_528_209_020, child_cells=0)
    assert out.get("volume_is_slab") is None
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu", (
        "an empty slab must not replace the artifact that does exist")
    assert "came back empty" in out["volume_why"], out["volume_why"]


def test_a_reader_that_falls_over_is_not_fatal_and_is_explained(staged):
    out, _m, _ws = staged(bytes_on_disk=5_528_209_020, blow_up=True)
    assert out.get("volume_is_slab") is None
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu"
    assert "failed" in out["volume_why"] and "still on disk" in out["volume_why"], \
        out["volume_why"]


def test_an_export_that_landed_nothing_is_left_alone(staged, tmp_path):
    for out in ({"volume": None, "volume_bytes": 0}, {"volume": "", "volume_bytes": None}, {}):
        before = dict(out)
        RA._slab(tmp_path, out, thin_axis=1)
        assert out == before, "the slab pass touched a run that exported no interior"


def test_the_review_pass_runs_the_slab_after_the_export(staged):
    """Ordering matters: the cut reads what the export LANDED, not what it was asked for."""
    import ast
    import inspect
    body = ast.parse(inspect.getsource(RA.review_aids).lstrip()).body[0]
    calls = [n.value.func for n in body.body
             if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)]
    names = [getattr(c, "id", getattr(c, "attr", "")) for c in calls]
    assert "_volume" in names and "_slab" in names, names
    assert names.index("_slab") > names.index("_volume"), names


def test_the_longest_stage_says_where_its_time_went(tmp_path, caplog):
    """`review_aids` is ONE name in `report["seconds"]` and it is the biggest one there.

    MEASURED on job 93e92d71: review_aids 2,830.7 s of a 7,325.7 s chain - 38.6%, 2.2x the snap
    (1,268.5 s) and the largest single item between a customer's upload and their viewer. Only
    one of its three passes could be priced after the fact, and only because foamToVTK happens
    to write its own `End: 506.39 s` line; the other 82% of the block had no number anywhere, so
    the one stage most worth attacking could not be attacked without paying for another run to
    find out where it went.
    """
    import logging
    with caplog.at_level(logging.INFO, logger=RA.__name__):
        out = RA.review_aids(tmp_path, [], bashrc="", refused=True, cells=0, thin_axis=2)

    secs = out.get("seconds")
    assert isinstance(secs, dict), out.keys()
    assert {"surface", "volume", "slab", "total"} <= set(secs), secs
    assert all(isinstance(v, (int, float)) and v >= 0 for v in secs.values()), secs
    # the total covers the three, so it cannot be smaller than any of them
    assert secs["total"] >= max(secs["surface"], secs["volume"], secs["slab"]), secs
    # ...and it reaches an operator, not just the report
    assert any("interior" in r.getMessage() and "slab" in r.getMessage()
               for r in caplog.records), [r.getMessage() for r in caplog.records]


def test_the_caller_hands_over_the_streamwise_axis(staged):
    """The plan is the only thing that knows it, so the runner must pass it."""
    import ast
    import inspect

    import meshpipeline.engines.bodyfit.runner as R
    src = inspect.getsource(R._run_bodyfit_local)
    call = next(n for n in ast.walk(ast.parse(src.lstrip()))
                if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "review_aids")
    kw = {k.arg for k in call.keywords}
    assert "thin_axis" in kw, kw
    assert "across_axis" in src and "depth_axis" in src


# ---------------------------------------------------------------------------------------------
# ...AND THE OBLIGATION THAT COULD NOT BE DISCHARGED EITHER WAY.
#
# `_cuts_that_can_be_shown` kept any `inspection_regions` row whose `shows_structure` was not
# False. Nothing in this bundle draws a frame, so every row it published arrived with no `frames`
# and `shows_structure` unset - which is not False - and all five of its generic bbox slices were
# named as an `exact_ids` obligation. `exact_ids` demands every id be PRODUCED; the render adapter
# offers no region with no frame a cell is countable in; so the review ended as
# reviewer_evidence_missing. The helper's own docstring makes the argument against this.

def _region_ob(manifest):
    """Through the PUBLIC accessor, which is what the reviewer calls, and with a volume claimed:
    an engine that declares `review_requires_the_interior` never waives a region obligation, but
    the waiver clause is what decides whether one is owed at all."""
    from meshpipeline.contracts.review_evidence import TargetKind
    from meshpipeline.engines.registry import get_spec
    man = dict(manifest)
    man.setdefault("mesh_paths", {"volume": "VTK/coolant_slab/internal.vtu"})
    obs = get_spec("bodyfit").expected_target_obligations(
        manifest=man, engine_params={}, purpose="conjugate_heat_transfer")
    return next((o for o in obs if o.kind == TargetKind.REGION), None)

def test_the_published_cuts_are_still_named_by_exact_id():
    """The behaviour that stands, and the reason the frame-keyed guard came back out.

    An unopenable volume was ending reviews as reviewer_evidence_missing, and suppressing the
    obligation here looked like a fix. It is not: `exact_ids` on the published cuts is what every
    region engine does, and dropping it would let a review pass with no interior looked at on an
    engine whose `review_requires_the_interior` is True. The cause was the 5.15 GiB volume, and
    the slab above is what closes it.
    """
    from meshpipeline.contracts.review_evidence import TargetKind
    from meshpipeline.engines.registry import get_spec

    m = {"inspection_regions": [{"name": "coolant_slab"}, {"name": "metal"}],
         "quality": {"regions": [{"name": "fluid"}, {"name": "solid"}]}}
    obs = [o for o in get_spec("bodyfit").expected_target_obligations(m, {}, "")
           if o.kind is TargetKind.REGION]
    assert obs, "no region obligation at all, so nothing requires the interior be looked at"
    assert obs[0].exact_ids == ("region:coolant_slab", "region:metal"), obs[0]


def test_a_refused_cut_is_left_out():
    """`shows_structure: false` is the measurement's own refusal, and an id the adapter will not
    offer cannot be demanded."""
    from meshpipeline.contracts.review_evidence import TargetKind
    from meshpipeline.engines.registry import get_spec

    m = {"inspection_regions": [{"name": "good"}, {"name": "blank", "shows_structure": False}],
         "quality": {"regions": [{"name": "fluid"}]}}
    obs = [o for o in get_spec("bodyfit").expected_target_obligations(m, {}, "")
           if o.kind is TargetKind.REGION]
    assert obs[0].exact_ids == ("region:good",), obs[0]


def test_the_slab_keeps_WHOLE_cells_so_the_count_it_publishes_is_cells(staged):
    """The published figure is narrated as cells, so it has to BE cells.

    pyvista's plain `clip_box` cuts the cells it crosses and tetrahedralises them. The slab would
    still look right in a picture and the number beside it would be a count of clip fragments.
    Measured in this repo's venv on a 64,000-voxel grid, a 1/20 slab: plain clip 19,200 cells,
    every one a tetrahedron; crinkled 3,200, every one a voxel. That is a factor of six on a
    figure this module prints as "the slab published here is N cells", and the reviewer is asked
    how many cells lie across the passage.

    The sibling route arrived at the same measurement on its own and refuses a plain clip for this
    exact reason, cfmesh_conjugate/native.py:1553.
    """
    out, mesh, _ = staged(bytes_on_disk=4_000_000_000)
    assert out.get("volume_is_slab") is True, out
    assert mesh.crinkled is True, (
        "the cut asked pyvista to slice cells open, so volume_slab_cells counts fragments")


def test_the_published_count_is_said_to_be_cells(staged):
    """Stated here because it is the reason the test above exists."""
    out, _, _ = staged(bytes_on_disk=4_000_000_000)
    assert "cells" in str(out.get("volume_why") or ""), out.get("volume_why")
    assert isinstance(out.get("volume_slab_cells"), int) and out["volume_slab_cells"] > 0, out
