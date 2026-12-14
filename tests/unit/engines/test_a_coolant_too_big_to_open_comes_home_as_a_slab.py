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

import json
import sys
import threading
import time
import types
from pathlib import Path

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


#: What the stub answers with, by name, so a failure mode is asked for rather than constructed at
#: each call site. "ok" runs the product's own child entry point in THIS process.
CHILD_OUTCOMES = ("ok", "timeout", "nospawn", "noanswer", "lies", "garbage", "unreadable",
                  "notadict", "miscount")

#: What pyvista's own VTK XML writer puts at the head of a saved slab, and THE QUOTES ARE DOUBLE.
#: Measured in this repo's venv on 2026-12-14: `NumberOfCells="4800"` out of
#: `UnstructuredGrid.save`, against foamToVTK's single-quoted `NumberOfCells='1200'` in
#: `_Foam.HEAD` below. The clip route saves with pyvista, so this is the header the file it
#: publishes actually carries, and `review_aids.SLAB_VTU_CELLS_RE` has to read both or the clip
#: route's published count can never be the file's own.
PV_HEAD = ('<?xml version="1.0"?>\n'
           '<VTKFile type="UnstructuredGrid" version="0.1" byte_order="LittleEndian" '
           'header_type="UInt32" compressor="vtkZLibDataCompressor">\n'
           '  <UnstructuredGrid>\n'
           '    <Piece NumberOfPoints="{points}" NumberOfCells="{cells}">\n')

#: What the "miscount" child's SAVED FILE says it holds, where its answer says `child_cells`. The
#: two disagreeing is the state the file's own header exists to settle.
MISCOUNT_CELLS = 6_999_000


def _child_in_process(monkeypatch, calls, outcome="ok"):
    """Run the clip child's REAL entry point here instead of spawning it, and record the argv.

    WHAT IS FAKED IS THE PROCESS BOUNDARY AND NOTHING ELSE. `RA.main` is the product's own `-m`
    entry point, so the task file it reads, the `keep`/box arithmetic it does, the
    `clip_box(crinkle=True)` it calls, the answer file it writes and everything `_slab` then does
    with that answer are all the product's. `calls` records what the product asked `subprocess.run`
    for, so the boundary itself is still asserted here; that the module it names resolves at all is
    `tests/unit/hygiene/test_reference_integrity.py`'s job, which scans every `"-m", "<module>"` in
    the shipped tree.

    AND THE REAL BOUNDARY - that a child releases this interpreter's GIL where a VTK call does not
    - IS PROVED SEPARATELY, against a real child and a real pyvista clip, in
    `test_the_beacon_keeps_pulsing_because_the_clip_is_in_a_child`. A stub cannot prove that and
    does not pretend to.

    THE pyvista UNDER IT IS WHICHEVER `sys.modules` CARRIES, which is what keeps both fixtures
    honest: `staged` puts a recording stand-in there and `mesher` puts a fatal one, and this stub
    changes neither.
    """
    import subprocess

    assert outcome in CHILD_OUTCOMES, outcome

    def run(argv, *a, timeout=None, **kw):
        argv = [str(x) for x in argv]
        calls.append({"argv": argv, "timeout": timeout})
        spec, answer = Path(argv[-2]), Path(argv[-1])
        if outcome == "nospawn":
            raise OSError(12, "Cannot allocate memory")
        if outcome == "timeout":
            # ...having got as far as part of the file, which is what a kill mid-`save` leaves.
            dest = Path(json.loads(spec.read_text())["dest"])
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"half a slab")
            raise subprocess.TimeoutExpired(argv, timeout or 0.0, output=b"", stderr=b"killed")
        if outcome == "noanswer":
            return subprocess.CompletedProcess(argv, 3, b"", b"the child fell over")
        if outcome == "garbage":
            # AN ANSWER FILE THAT PARSES AND MEANS NOTHING: a truncated write, a disk that lied, a
            # child from another version. Every value here is the wrong TYPE for its key.
            answer.write_text(json.dumps({"cells": "lots", "slab_cells": [1, 2],
                                          "bytes": None, "box": "nope"}))
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        if outcome == "lies":
            answer.write_text(json.dumps({"cells": 10, "slab_cells": 5, "bytes": 99}))
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        if outcome == "unreadable":
            # AN ANSWER THAT IS NOT JSON AT ALL: a write killed partway, a disk that lied, a child
            # that printed over its own answer. The file is there and `json.loads` raises on it.
            answer.write_text('{"cells": 4000000, "slab_cells": 70000')
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        if outcome == "notadict":
            # IT PARSES AND IT IS NOT A RECORD. A list has no `.get`, so the guard that refuses it
            # is the difference between a reason and an AttributeError through a pass that
            # nothing wraps.
            answer.write_text(json.dumps([{"cells": 4_000_000, "slab_cells": 7_000_000}]))
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        if outcome == "miscount":
            # THE CHILD'S ANSWER AND THE CHILD'S FILE DISAGREE: the product's own entry point runs
            # and answers with what it cut, and then the saved file is replaced by one whose
            # header - pyvista's, double-quoted - states a different number. A save killed at 60%
            # of its bytes leaves exactly this: an answer that is true of memory and a file that
            # is not.
            RA.main([str(spec), str(answer)])
            dest = Path(json.loads(spec.read_text(encoding="utf-8"))["dest"])
            dest.write_bytes(PV_HEAD.format(points=2 * MISCOUNT_CELLS,
                                            cells=MISCOUNT_CELLS).encode() + b"x" * 4096)
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        RA.main([str(spec), str(answer)])
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", run)
    return calls


@pytest.fixture()
def staged(tmp_path, monkeypatch):
    """A workspace with an exported interior on disk, and `out` as `_volume` leaves it."""
    def go(*, bytes_on_disk, cells=4_000_000, bounds=(0.0, 0.1, 0.0, 0.004, 0.0, 0.001),
           thin_axis=2, child_cells=None, blow_up=False, bbox=None, child="ok",
           budget_left_s=None):
        vol = "VTK/fluid/case_0/internal.vtu"
        p = tmp_path / vol
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"v")
        mesh = _Mesh(cells, bounds, child_cells=child_cells)
        monkeypatch.setitem(sys.modules, "meshpipeline.sandbox.backend",
                            _fake_pv(mesh, blow_up=blow_up))
        # THE CLIP IS A CHILD PROCESS NOW, and the stub runs its real entry point here - see
        # `_child_in_process` for what that does and does not prove.
        mesh.child_calls = _child_in_process(monkeypatch, [], child)
        out = {"volume": vol, "volume_bytes": int(bytes_on_disk), "bbox": bbox}
        RA._slab(tmp_path, out, thin_axis=thin_axis, budget_left_s=budget_left_s)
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
    RE-MEASURED in this repo's venv on 2026-12-14, on a 40x40x40 (64,000-voxel) grid clipped to
    1/20 of its z span: plain clip 54,400 cells, every one VTK_TETRA; crinkled 4,800, every one
    VTK_VOXEL. That is a factor of 11.3 on a figure this module prints as "the slab published here
    is N cells", and the reviewer is asked how many cells lie across the passage.

    THE 19,200 AND 3,200 THIS USED TO QUOTE ARE NOT THAT MEASUREMENT, and the sibling did not
    reach them either: `cfmesh_conjugate/native.py:1553` records 64,000 plain against 6,400
    crinkled on a 64,000-cell grid, which is a third pair again, off three merged planes of a
    different mesh. The cross-reference is struck in `_clip_child` and here; the figures above are
    this box's, from one script.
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


# ---------------------------------------------------------------------------------------------
# THE SLAB IS CUT BY THE MESHER NOW, AND THE CLIP ABOVE IS THE FALLBACK.
#
# WHAT THE CLIP COST, measured on the delivered 69,313,632-cell run (job 93e92d71), now that
# `review_aids` times its three passes separately:
#
#   review_aids total      2,830.7 s   38.6% of a 7,325.7 s mesh chain, its largest single item
#   _surface                  34.1 s
#   the interior export      506.4 s   log.foamToVTK: "End: 506.39 s, 51334720 kB (peak)"
#   _slab                 ~2,290   s   pv.read of 2,564,845,486 B + one crinkle clip over
#                                      23,766,801 cells, to publish 701,467,124 B
#
# So 2.56 GB was written in order that 0.70 GB of it could be kept, and the keeping cost 4.5x the
# writing. `topoSet` cuts the same slab as a cellSet - whole cells, no fragments, which is
# `crinkle=True`'s semantics by construction - and `foamToVTK -cellSet` exports that set alone, so
# the 2.56 GB is never written, never read back and never clipped.
#
# PROBED IN THE DEPLOYED IMAGE (mesh@sha256:bd444ec2fa19, OpenFOAM v2412 patch 260127) before any
# of this was written, because `foamToVTK -help` lists neither flag and `-help-full` lists both:
#   - `-constant -noZero -noFaceZones -region fluid -cellSet coolant_slab` -> rc 0, writing
#     VTK/fluid/coolant_slab_0/internal.vtu: `-region` keeps the region level and `-cellSet` names
#     the time directory after the SET, not after the case.
#   - the set must be at constant/<region>/polyMesh/sets/<name>; from constant/polyMesh/sets/ the
#     export FOAM-FATALs on `cannot find file`, after creating two empty directories.
#   - the .vtu's cell count IS the cellSet's size, exactly, every cell a whole mesh cell.
#   - `topoSet -region fluid` needs its dict at system/<region>/topoSetDict and needs no
#     fvSchemes/fvSolution beside it.
#
# AND THE ONE THING THE IDEA HAD TO ABSORB: foamToVTK writes UNCOMPRESSED binary (no compression
# option in this image) where `pyvista.save` compresses by default - 72.75 B a cell against
# 29.51 B a cell on the delivered run's own numbers. So the slab is sized in CELLS against the
# export's own measured bytes a cell, and it holds fewer cells than the clip's did for the same
# budget. It is still a cross-section of the whole channel array.

class _Foam:
    """A stand-in for `runner._run`: it records the argv and fakes each tool's output.

    THE TOOLS ARE FAKED AND THE WIRING IS NOT. Every path, every flag and every parse below is
    the product's; what this supplies is the two things only OpenFOAM can - the line `topoSet`
    prints and the tree `foamToVTK` leaves.
    """

    #: THE HEADER A REAL EXPORT CARRIES, single quotes and all. Probed in bd444ec2fa19:
    #: `NumberOfCells='1200'`, which a grep for NumberOfCells="..." does not find. The product
    #: reads this to publish the slab's cell count, so a fake that wrote a file without it would
    #: be exercising a file foamToVTK never writes.
    HEAD = ("<?xml version='1.0'?>\n"
            "<VTKFile type='UnstructuredGrid' version='1.0' byte_order='LittleEndian'>\n"
            "  <UnstructuredGrid>\n"
            "    <Piece NumberOfPoints='{points}' NumberOfCells='{cells}'>\n")

    def __init__(self, ws, *, sizes=(1_000,), export_bytes=1_000, set_file=True,
                 set_rc=0, export_rc=0, export_lands=True, say_size=True,
                 export_marker=True, vtu_header=True, vtu_cells=None, full_marker=True):
        self.ws = ws
        self.sizes = list(sizes)
        self.export_bytes = export_bytes
        self.set_file = set_file
        self.set_rc = set_rc
        self.export_rc = export_rc
        self.export_lands = export_lands
        self.say_size = say_size
        #: the `.vtm` foamToVTK writes once a time directory is COMPLETE. False fakes the export
        #: that was killed partway: bytes on the disk and no marker beside them.
        self.export_marker = export_marker
        #: the same marker on the WHOLE-INTERIOR export. Separate from `export_marker` because
        #: the two routes answer an unfinished export differently and on purpose: the slab's falls
        #: back to this export, and this export has nothing after it, so it publishes and says so.
        self.full_marker = full_marker
        #: False fakes a file whose header never made it out - bytes that state no cell count.
        self.vtu_header = vtu_header
        #: what the header says, when it is not the size topoSet just reported.
        self.vtu_cells = vtu_cells
        self.last_size = 0
        self.calls = []

    @property
    def set_calls(self):
        return [c for c in self.calls if c[0] == "topoSet"]

    @property
    def cellset_exports(self):
        return [c for c in self.calls if c[0] == "foamToVTK" and "-cellSet" in c]

    @property
    def full_exports(self):
        return [c for c in self.calls if c[0] == "foamToVTK" and "-cellSet" not in c]

    def __call__(self, case, argv, log, *, bashrc, timeout):
        from pathlib import Path
        argv = tuple(argv)
        self.calls.append(argv)
        ws = Path(case)
        (ws / log).write_text("faked", encoding="utf-8")
        if argv[0] == "topoSet":
            n = self.sizes.pop(0) if self.sizes else 0
            self.last_size = n
            if self.set_file and n:
                sets = ws / "constant" / "fluid" / "polyMesh" / "sets"
                sets.mkdir(parents=True, exist_ok=True)
                (sets / RA.SLAB_SET).write_bytes(b"c" * 128)
            said = f"Created cellSet {RA.SLAB_SET}\ncellSet {RA.SLAB_SET} now size {n}\n"
            return self.set_rc, (said if self.say_size and n else "no set was made\n")
        if argv[0] == "foamToVTK":
            stem = RA.SLAB_SET if "-cellSet" in argv else "case"
            # `export_lands` is the SLAB export only: the fallback is what the slab falls back TO,
            # so a fake that kills both of them tests nothing the product can reach.
            if self.export_lands or stem != RA.SLAB_SET:
                d = ws / "VTK" / "fluid" / f"{stem}_0"
                d.mkdir(parents=True, exist_ok=True)
                n = self.last_size if self.vtu_cells is None else self.vtu_cells
                head = (self.HEAD.format(points=max(1, int(n) * 2), cells=int(n)).encode()
                        if self.vtu_header else b"")
                with open(d / "internal.vtu", "wb") as fh:
                    # SPARSE PAST THE HEADER. Nothing reads those bytes - the product reads the
                    # header and `stat()` - and a real one of these is 2.56 GB.
                    fh.write(head)
                    if self.export_bytes > len(head):
                        fh.truncate(self.export_bytes)
                marked = self.export_marker if stem == RA.SLAB_SET else self.full_marker
                if marked:
                    d.with_suffix(".vtm").write_text("<VTKFile/>", encoding="utf-8")
            else:                                        # killed partway: a tree and no marker
                (ws / "VTK" / "fluid" / f"{stem}_0").mkdir(parents=True, exist_ok=True)
            return self.export_rc, "End: 1.0 s\n"
        raise AssertionError(f"the review ran an unexpected tool: {argv}")


@pytest.fixture()
def mesher(tmp_path, monkeypatch):
    """A delivered workspace, `runner._run` faked, and pyvista made fatal.

    WHAT MAKING pyvista FATAL PROVES, said as what it is rather than as "the clip would raise".
    This used to say `_slab` "wraps its whole body in `except Exception`", which is the opposite of
    the code: `_slab` wraps ONE line, the `_clip_in_child` call, and nothing else - a guard added
    on 2026-12-14 for the report, not for this. What keeps a fatal pyvista from raising through it
    is the CHILD: `_clip_child` catches everything and answers `{"error": why}`, and
    `_clip_in_child` turns every way a child can fail into the same shape. So a raise is still not
    what fails a test here, for a reason one layer down from the one this claimed.

    What a fall-through to the clip does instead is leave `out["volume"]` on the FULL export's
    path with a `volume_why` saying the cut failed - so the reader never silently gets a published
    slab that the clip cut while the assertions below read as though the cellSet route produced
    it. The whole claim of this route is that nothing reads a 2.56 GB file back, and this is what
    keeps the file's assertions honest about which route did the reading.

    `prior` stages time directories that were on the disk BEFORE the route ran, which is how the
    resolver is held to picking the set it asked for rather than whatever sorts or indexes last.
    """
    import meshpipeline.engines.bodyfit.runner as R

    def go(*, fluid_cells=35_253_389, bbox=(0.0, 0.0, 0.0, 0.1, 0.004, 0.001), index_bbox=None,
           thin_axis=2, prior=(), **kw):
        foam = _Foam(tmp_path, **kw)
        for stem, cells in prior:
            d = tmp_path / "VTK" / "fluid" / stem
            d.mkdir(parents=True, exist_ok=True)
            (d / "internal.vtu").write_bytes(
                _Foam.HEAD.format(points=cells * 2, cells=cells).encode())
            d.with_suffix(".vtm").write_text("<VTKFile/>", encoding="utf-8")
        monkeypatch.setattr(R, "_run", foam)
        monkeypatch.setitem(sys.modules, "meshpipeline.sandbox.backend",
                            _fake_pv(_Mesh(1, (0, 1, 0, 1, 0, 1)), blow_up=True))
        # ...AND THE CLIP IS A CHILD NOW, so making pyvista fatal only stays fatal if the child is
        # this process. A real `subprocess.run` would import a REAL pyvista, which knows nothing of
        # `sys.modules` here, and a fall-through to the clip would then quietly go and read the
        # fake export off the disk. The stub keeps the fixture's whole claim intact.
        foam.child_calls = _child_in_process(monkeypatch, [], "ok")
        if index_bbox is not None:
            import json
            idx = tmp_path / "constant" / "fluid" / "polyMesh" / "boundaryIndex"
            idx.mkdir(parents=True, exist_ok=True)
            (idx / "meta.json").write_text(json.dumps(
                {"bbox": {"min": list(index_bbox[:3]), "max": list(index_bbox[3:])}}))
        out = {"volume": None, "bbox": list(bbox) if bbox else None}
        seconds: dict = {}
        RA._volume(tmp_path, ["fluid", "solid"], bashrc="/dev/null", refused=False,
                   cells=fluid_cells * 2, fluid_cells=fluid_cells, thin_axis=thin_axis,
                   budget_left_s=None, out=out, seconds=seconds)
        RA._slab(tmp_path, out, thin_axis=thin_axis)
        return out, foam, seconds, tmp_path
    return go


def test_the_whole_interior_is_never_written_when_a_slab_is_what_gets_published(mesher):
    """THE POINT OF THE CHANGE, asserted as an absence: no full export ran at all."""
    out, foam, _s, ws = mesher(sizes=(11_000_000,), export_bytes=800_000_000)

    assert out["volume"] == f"VTK/fluid/{RA.SLAB_SET}_0/internal.vtu", out
    assert out["volume_is_slab"] is True
    assert out["volume_slab_route"] == RA.SLAB_ROUTE_SET, out.get("volume_slab_route_why")
    assert foam.full_exports == [], (
        "the whole interior was exported anyway, which is the 506.4 s and the 2.56 GB this "
        "change exists to not spend")
    assert not (ws / "VTK" / "fluid" / "case_0").exists()
    assert (ws / out["volume"]).is_file(), "the published path is not a file"
    assert out["volume_bytes"] == 800_000_000 == (ws / out["volume"]).stat().st_size


def test_the_set_is_cut_and_exported_with_the_argv_the_image_was_probed_with(mesher):
    """Every flag here was measured in the deployed image; none of it is inferred from a manual."""
    out, foam, _s, ws = mesher(sizes=(11_000_000,))

    assert foam.set_calls == [("topoSet", "-region", "fluid")], foam.calls
    assert "-dict" not in foam.set_calls[0], (
        "a bare relative -dict is itself region-redirected and FOAM-FATALs; the dict goes to "
        "system/<region>/ instead")
    export = foam.cellset_exports[0]
    assert export[:len(RA.VOLUME_ARGV)] == RA.VOLUME_ARGV, export
    assert export[export.index("-cellSet") + 1] == RA.SLAB_SET
    # ...and the slab's own boundary tree is never written, because `review_surface` would prefer
    # it over the boundary index and publish a slab's cut faces as the REQUIRED mesh.msh
    assert "-no-boundary" in export, export
    assert out["volume_slab_set"] == RA.SLAB_SET


def test_the_dict_lands_where_region_resolves_it_and_the_set_lands_where_the_export_reads_it(
        mesher):
    """Probed: with the dict at system/topoSetDict, `topoSet -region fluid` dies on `cannot find
    file ".../system/fluid/topoSetDict"`; with the SET at constant/polyMesh/sets/ the export dies
    on `cannot find file ".../constant/fluid/polyMesh/sets/coolant_slab"`. Two paths, two FATALs,
    both checked here rather than in a container."""
    out, _foam, _s, ws = mesher(sizes=(11_000_000,))

    dict_path = ws / "system" / "fluid" / RA.SLAB_SET_DICT
    assert dict_path.is_file(), "the region's topoSetDict was not written where -region reads it"
    body = dict_path.read_text()
    assert "boxToCell" in body and "cellSet" in body and RA.SLAB_SET in body, body
    assert out["volume_slab_route"] == RA.SLAB_ROUTE_SET


def test_a_set_the_export_cannot_see_is_not_exported_at_all(mesher):
    """The catastrophic failure this guards: topoSet says it cut 11 M cells, writes them somewhere
    the export does not look, and `foamToVTK` FOAM-FATALs after creating two empty directories -
    which a glob for what landed then reads as an export that died."""
    out, foam, _s, _ws = mesher(sizes=(11_000_000,), set_file=False)

    assert foam.cellset_exports == [], "the export ran on a set that was not on the disk"
    assert len(foam.full_exports) == 1, foam.calls
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu", out


def test_the_box_is_aimed_at_the_budget_from_the_coolants_own_cells(mesher):
    """THE CLIP ROUTE'S ARITHMETIC WITH ONE SUBSTITUTION, and the two agree to four digits.

    `keep = budget / size`, where the clip route's `size` is the measured bytes of a file on the
    disk and this one's is `fluid_cells * EXPORT_BYTES_PER_CELL`. On the delivered run:
    902,089,932 / (35,253,389 x 72.75) = 0.35173 against the 902,089,932 / 2,564,845,486 = 0.35171
    the clip computed from the file itself.
    """
    out, _foam, _s, _ws = mesher(sizes=(11_000_000,))

    first = out["volume_slab_tries"][0]["keep"]
    measured = 902_089_932 / 2_564_845_486
    assert abs(first - measured) < 1e-3, (first, measured)
    assert abs(RA.EXPORT_BYTES_PER_CELL - 2_564_845_486 / 35_253_389) < 0.01, (
        "the constant is not the delivered run's own bytes over its own cells")


def test_the_box_is_re_cut_from_the_size_toposet_actually_measured(mesher):
    """The first box is a MEASUREMENT, not a result. On the delivered run 35.17% of the streamwise
    span held 67.4% of the fluid's cells (23,766,801 of 35,253,389), so a box sized as if they were
    spread evenly comes back 1.9x too full - and the only way to know that is to cut it and read
    `cellSet coolant_slab now size N` off topoSet's own log."""
    out, foam, _s, _ws = mesher(sizes=(23_766_801, 11_000_000), export_bytes=820_000_000)

    assert len(foam.set_calls) == 2, foam.calls
    keeps = [t["keep"] for t in out["volume_slab_tries"]]
    assert keeps[1] < keeps[0], keeps
    assert out["volume_slab_cells"] == 11_000_000, out
    assert out["volume_slab_tries"][0]["cells"] == 23_766_801
    # THE CEILING IS THE GATE, NOT THE AIM. 23,766,801 x 77.7 = 1,846,680,437 B, past the
    # 1,288,699,904 B ceiling, which is why this box was re-cut. It used to assert against
    # `_slab_budget_bytes()` (the 70% aim) - still true here and no longer the gate that fires,
    # so it pinned the asymmetry that was removed rather than the behaviour.
    assert out["volume_slab_tries"][0]["predicted_bytes"] > RA._slab_ceiling_bytes()
    assert foam.full_exports == []


def test_a_whole_interior_that_never_finished_writing_is_published_AND_SAID_SO(mesher):
    """The full-export path's answer to the same hazard BLOCKER 1 closed for the slab, which is a
    different answer on purpose.

    `review_volume` -> `prefer_finished` falls back to an unmarked time directory by its own
    argued design, and here that is right: there is no second copy of the interior to publish
    instead, so refusing would cost the review its coolant rather than cost it time. What was
    missing is that the report said NOTHING either way, so a truncated `internal.vtu` and a
    complete one arrived in it identical - and the truncated case is the one on record, a run
    whose last .vtp stopped mid-base64 that terminated "delivered with the review inconclusive"
    on a mesh that had passed every gate.

    So: still published, and now named. The slab route is asserted alongside it to pin that the
    two answers are different, and that this one is not the slab's precondition leaking across.
    """
    out, foam, _s, ws = mesher(sizes=(30_000_000, 29_000_000, 28_000_000), full_marker=False)

    assert len(foam.full_exports) == 1, foam.calls
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu", out
    assert out["volume_unfinished"] is True, (
        "a whole interior with no .vtm beside it was published with nothing in the report to say "
        "it may not open")
    assert "did not finish writing" in out["volume_unfinished_why"]
    assert not (ws / "VTK" / "fluid" / "case_0.vtm").exists()
    assert out.get("volume_bytes")


def test_a_whole_interior_that_DID_finish_is_not_flagged(mesher):
    """The control, so the flag above is a reading of the disk and not a constant."""
    out, foam, _s, ws = mesher(sizes=(30_000_000, 29_000_000, 28_000_000))

    assert len(foam.full_exports) == 1, foam.calls
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu", out
    assert "volume_unfinished" not in out, out
    assert (ws / "VTK" / "fluid" / "case_0.vtm").is_file()


def test_a_box_that_never_comes_down_falls_back_instead_of_publishing_nothing(mesher):
    """A review artifact is not worth failing a finished mesh over, so every refusal here hands
    the mesh to the route that measures rather than predicts."""
    too_many = (30_000_000, 29_000_000, 28_000_000)
    out, foam, _s, _ws = mesher(sizes=too_many)

    assert len(foam.set_calls) == RA.SLAB_SET_ATTEMPTS, foam.calls
    assert foam.cellset_exports == []
    assert len(foam.full_exports) == 1
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu", out
    assert "attempts" in out["volume_slab_route_why"], out["volume_slab_route_why"]


def test_a_slab_bigger_than_the_worker_can_open_is_given_up_not_published(mesher):
    """Published, this would BE the original defect: `build_backend` declines a volume over
    VOLUME_READ_CEILING_BYTES and sets volume=None, `expand_region_targets` then offers no region,
    and the review ends reviewer_evidence_missing on a mesh that passed every gate."""
    from meshpipeline.sandbox.render_adapter import VOLUME_READ_CEILING_BYTES

    out, foam, _s, ws = mesher(sizes=(11_000_000,),
                               export_bytes=VOLUME_READ_CEILING_BYTES + 1)

    assert out.get("volume_is_slab") is None, out
    assert not (ws / "VTK" / "fluid" / f"{RA.SLAB_SET}_0").exists(), (
        "a slab nobody can open was left on the disk, where newest_time ties with the full "
        "export at index 0 and breaks the tie on ASCII name order")
    assert len(foam.full_exports) == 1
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu"
    assert f"{VOLUME_READ_CEILING_BYTES:,}" in out["volume_slab_route_why"], \
        out["volume_slab_route_why"]


def test_a_slab_over_the_aim_but_inside_the_ceiling_is_published_and_said_out_loud(mesher, caplog):
    """The band between the aim and the hard refusal, and why it is not thrown away. The budget is
    70% of the ceiling because the AIM is made with an estimate; this file's size was read off the
    disk. Throwing it away costs the 506.4 s export plus the ~2,290 s clip for a miss of a few
    percent, so it is published - with the number in the report and a warning in the log."""
    import logging

    budget = RA._slab_budget_bytes()
    with caplog.at_level(logging.WARNING, logger=RA.__name__):
        out, foam, _s, _ws = mesher(sizes=(11_000_000,), export_bytes=budget + 1_000)

    assert out["volume_is_slab"] is True
    assert out["volume_over_budget_bytes"] == budget + 1_000, out
    assert foam.full_exports == []
    assert any("over the" in r.getMessage() for r in caplog.records), \
        [r.getMessage() for r in caplog.records]


def test_a_slab_export_that_never_finished_is_not_published(mesher):
    """AN UNFINISHED EXPORT MUST FALL BACK, AND IT WAS BEING PUBLISHED.

    `_export_slab_set` logged foamToVTK's exit code and then answered with whatever
    `review_volume` resolved, and `foam_export_times.prefer_finished` is "a preference and not a
    precondition" - its body is `finished = [...]; return finished or list(time_dirs)` - so a
    `coolant_slab_0/` holding a part-written `internal.vtu` with NO `coolant_slab_0.vtm` beside it
    still resolved. It was then published as the review's interior, with the cell count taken off
    topoSet's log: a number about a file that was never finished. Both the clip fallback and the
    whole-interior export were skipped.

    Driven here the way it was driven in the product: the export returns rc -9 (`runner._run`'s
    stall kill) after writing 500,000,008 B and no marker.
    """
    out, foam, _s, ws = mesher(sizes=(11_000_000,), export_bytes=500_000_008,
                               export_marker=False, export_rc=-9)

    assert out.get("volume_is_slab") is None, out
    assert out.get("volume_slab_cells") is None, out
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu", out
    assert len(foam.full_exports) == 1, foam.calls
    assert not (ws / "VTK" / "fluid" / f"{RA.SLAB_SET}_0").exists(), (
        "the unfinished export outlived the attempt, where newest_time ties with the full export")
    assert "landed no readable interior" in out["volume_slab_route_why"]


def test_prefer_finished_is_still_a_preference_for_everybody_else():
    """THE PRECONDITION IS THIS ROUTE'S AND IS NOT A CHANGE TO THE RESOLVER. `prefer_finished`
    falls back on purpose - "a readable internal.vtu whose marker is missing for any reason at all
    would leave the review with no surface where today it has one" - and the surface builder is
    the caller that depends on it."""
    from meshpipeline.engines.foam_export_times import prefer_finished

    assert prefer_finished(["a", "b"]) == ["a", "b"], (
        "the shared resolver was made strict, which costs every other caller a readable export")


def test_the_published_cell_count_is_read_off_the_written_file(mesher):
    """THE NUMBER CANNOT OUTLIVE THE BYTES IT DESCRIBES. It was `int(size)` - what topoSet printed
    before anything was exported - so a file that landed with fewer cells in it than the set held
    was still narrated with the set's number. `volume_slab_cells` is what a reviewer is told they
    are looking at, so it is read out of the artifact they open.

    AND THE QUOTES ARE SINGLE, which is the part that had to be probed: foamToVTK writes
    `NumberOfCells='1200'`, and a reader looking for `NumberOfCells="..."` finds nothing in any
    real export.
    """
    out, _foam, _s, ws = mesher(sizes=(11_000_000,), vtu_cells=9_900_000)

    assert out["volume_slab_cells"] == 9_900_000, out
    assert out["volume_slab_tries"][0]["cells"] == 11_000_000, (
        "topoSet's own number is still recorded, as the attempt it was")
    assert "9,900,000 cells" in out["volume_why"], out["volume_why"]
    head = (ws / out["volume"]).read_bytes()[:512]
    assert b"NumberOfCells='9900000'" in head and b'NumberOfCells="' not in head, head[:200]
    assert RA._vtu_cells(ws / out["volume"]) == 9_900_000


def test_a_file_that_states_no_cell_count_is_not_published_as_cells(mesher):
    """Every finished export states one in its opening `<Piece>`, so a file that does not was cut
    off before its header was complete - and publishing it would mean narrating topoSet's number
    over bytes nothing has counted."""
    out, foam, _s, ws = mesher(sizes=(11_000_000,), vtu_header=False)

    assert out.get("volume_is_slab") is None, out
    assert len(foam.full_exports) == 1, foam.calls
    assert "does not state its own cell count" in out["volume_slab_route_why"]
    assert not (ws / "VTK" / "fluid" / f"{RA.SLAB_SET}_0").exists()


def test_the_slab_is_published_because_it_was_asked_for_by_name(mesher):
    """THE WIRING AND NOT THE RESOLVER, which is what was untested: `review_volume` was pinned on
    its own and the CALL was not, so dropping `cell_set=SLAB_SET` at the call site left every test
    in this file passing. `-cellSet` names the time directory after the SET, so both shapes are
    `<stem>_<n>`; `newest_time` reads either and cannot tell them apart.

    Here a finished full export sits on the disk at a LATER time index - the two-time case
    `foam_export_times.newest_time` documents from a live run, constant and the blank field time -
    so "whatever is newest" and "the set I asked for" are different directories and the published
    volume says which was asked.
    """
    out, foam, _s, ws = mesher(sizes=(11_000_000,), prior=(("case_1", 4_321),))

    assert out["volume"] == f"VTK/fluid/{RA.SLAB_SET}_0/internal.vtu", out
    assert out["volume_slab_cells"] == 11_000_000, (
        "the count came off another export's file", out)
    assert out["volume_is_slab"] is True
    assert foam.full_exports == [], foam.calls
    assert (ws / "VTK" / "fluid" / "case_1" / "internal.vtu").is_file(), (
        "the fixture staged nothing, so this proves nothing")


def test_a_slab_the_post_export_gate_would_publish_is_not_refused_before_it_is_cut(mesher):
    """THE TWO GATES AGREE NOW, AND THE ASYMMETRY WAS COSTING THE WHOLE SAVING.

    The pre-export loop accepted a box only when `size x SLAB_BYTES_PER_CELL <= budget`, with no
    slack whatever, while the post-export gate publishes anything up to
    `VOLUME_READ_CEILING_BYTES` - 1.43x the aim - and records the overshoot in
    `volume_over_budget_bytes`. So a slab PREDICTED one byte over the aim was abandoned after up
    to three full-region `boxToCell` walks, where an identical slab MEASURED at 1.42x the aim was
    published. On the delivered run's own cell distribution that is the ordinary case: the first
    box comes back about 1.9x as full as an even spread predicts and each re-aim converges from
    above, so the three attempts end in a fallback that pays the 506.4 s export and the ~2,290 s
    clip on top of the walks.
    """
    budget, ceiling = RA._slab_budget_bytes(), RA._slab_ceiling_bytes()
    over_the_aim = int(budget / RA.SLAB_BYTES_PER_CELL) + 100_000
    predicted = over_the_aim * RA.SLAB_BYTES_PER_CELL
    assert budget < predicted <= ceiling, (budget, predicted, ceiling)

    out, foam, _s, _ws = mesher(sizes=(over_the_aim,), export_bytes=budget + 2_000)

    assert len(foam.set_calls) == 1, (
        "the box was re-cut for a prediction the post-export gate would have published",
        foam.calls)
    assert out["volume_is_slab"] is True, out.get("volume_slab_route_why")
    assert foam.full_exports == [], foam.calls
    assert out["volume_over_budget_bytes"] == budget + 2_000, out


def test_a_prediction_past_the_hard_ceiling_is_still_re_cut(mesher):
    """The other side of the same gate: the ceiling is real and is not the budget deleted. A box
    predicted past what a review worker can open at ALL is re-aimed at the aim - not at the
    threshold it just failed, which would leave the estimate's own error either side of it."""
    ceiling = RA._slab_ceiling_bytes()
    too_big = int(ceiling / RA.SLAB_BYTES_PER_CELL) + 1_000_000
    out, foam, _s, _ws = mesher(sizes=(too_big, 11_000_000), export_bytes=800_000_000)

    assert len(foam.set_calls) == 2, foam.calls
    keeps = [t["keep"] for t in out["volume_slab_tries"]]
    assert keeps[1] < keeps[0], keeps
    assert out["volume_slab_tries"][0]["predicted_bytes"] > ceiling
    assert out["volume_is_slab"] is True and out["volume_slab_cells"] == 11_000_000


def test_the_published_count_is_the_cellsets_own_size_so_it_is_whole_cells(mesher):
    """A cellSet is `crinkle=True` BY CONSTRUCTION - whole cells, no cutting, no fragments - which
    is the entire reason the clip asked for crinkling. Probed: the exported .vtu's NumberOfCells is
    the set's size exactly, every cell a hexahedron, bounds snapped to the box."""
    out, _foam, _s, _ws = mesher(sizes=(11_000_000,))

    assert out["volume_slab_cells"] == 11_000_000
    assert "11,000,000 cells" in out["volume_why"], out["volume_why"]
    assert "cellSet" in out["volume_why"], out["volume_why"]


def test_the_coolants_own_bounds_are_preferred_over_the_whole_parts(mesher):
    """The clip read its box off the file it was clipping. With no such file the bounds come from
    the mesh: the fluid region's own boundary index first - the min/max of its boundary-face
    centroids, half a cell short of the true extent, 0.015% of a 55 mm span - and the review
    surface's gmsh box only as a fallback, because that one covers EVERY region and on a cold
    plate is the metal's."""
    out, _foam, _s, _ws = mesher(sizes=(11_000_000,), thin_axis=0,
                                 bbox=(0.0, 0.0, 0.0, 0.2, 0.02, 0.01),
                                 index_bbox=(0.01, 0.0, 0.0, 0.11, 0.004, 0.001))

    assert "boundary index" in out["volume_slab_bounds_why"], out["volume_slab_bounds_why"]
    box = out["volume_slab_box"]
    # centred on the COOLANT's midpoint (0.06), not the part's (0.1)
    assert abs((box[0] + box[1]) / 2 - 0.06) < 1e-9, box
    # and the two axes it is not thin along still span the whole array
    assert box[2] < 0.0 and box[3] > 0.004, box


def test_with_no_bounds_at_all_the_route_stands_down_rather_than_guessing(mesher):
    out, foam, _s, _ws = mesher(sizes=(11_000_000,), bbox=None)

    assert foam.set_calls == [], "a box was cut with no bounds to cut it out of"
    assert len(foam.full_exports) == 1
    assert "bounding box" in out["volume_slab_route_why"], out["volume_slab_route_why"]


def test_without_the_coolants_own_cell_count_the_old_route_runs_unchanged(mesher):
    """`report["zones"]` is parsed from the cellZones FILE and can come back as `{"why": ...}`.
    The caller's summed `cells` is every region's - about 2x the coolant's on a cold plate - so
    there is nothing honest to aim with, and the whole interior is exported as it always was."""
    out, foam, _s, _ws = mesher(fluid_cells=0, sizes=(11_000_000,))

    assert foam.set_calls == [] and len(foam.full_exports) == 1, foam.calls
    assert "own cell count was not passed in" in out["volume_slab_route_why"]


def test_an_interior_that_fits_is_exported_whole_and_not_slabbed(mesher):
    """A slab of a volume the worker can already open throws cells away for nothing."""
    out, foam, _s, _ws = mesher(fluid_cells=1_000_000, sizes=(900_000,), export_bytes=1_000)

    assert foam.set_calls == [], foam.calls
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu"
    assert out.get("volume_is_slab") is None
    assert "inside the" in out["volume_slab_route_why"], out["volume_slab_route_why"]


def test_the_sets_labellist_is_not_shipped_to_the_customer(mesher):
    """topoSet writes the set as an ascii labelList of every selected cell - order 8-11 B a cell,
    so 0.2-0.3 GB at the delivered run's 23.8 M - under the region's polyMesh, which the
    deliverable's two-star `must_contain` carries home byte for byte. The export has read it by
    then and nothing after this pass opens a mesh."""
    out, _foam, _s, ws = mesher(sizes=(11_000_000,))

    assert not (ws / "constant" / "fluid" / "polyMesh" / "sets" / RA.SLAB_SET).exists()
    assert out["volume_slab_set_bytes"] == 128, out
    assert out["volume_is_slab"] is True


def test_a_failed_slab_leaves_no_tree_for_the_full_export_to_be_confused_with(mesher):
    """`newest_time` scores a time directory by its trailing `_<n>` and breaks a tie on ASCII name
    order, so `coolant_slab_0` left beside `case_0` - both index 0 - would BE the published volume
    and `volume_bytes` would be read off the wrong file."""
    out, foam, _s, ws = mesher(sizes=(11_000_000,), export_lands=False)

    assert not (ws / "VTK" / "fluid" / f"{RA.SLAB_SET}_0").exists(), (
        "the failed attempt's directory outlived the attempt")
    assert len(foam.full_exports) == 1
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu", out
    assert "landed no readable interior" in out["volume_slab_route_why"]


def test_the_two_commands_are_priced_separately(mesher):
    """`review_aids` is the largest item in `report["seconds"]` and only one of its three passes
    could ever be priced after the fact. The pass that replaces the 2,290 s clip is not allowed to
    be a number nobody has either."""
    _out, _foam, seconds, _ws = mesher(sizes=(23_766_801, 11_000_000))

    assert {"slab_set", "slab_export"} <= set(seconds), seconds
    assert all(isinstance(v, (int, float)) and v >= 0 for v in seconds.values()), seconds


def test_the_interiors_size_is_the_file_it_published_and_not_the_tree(tmp_path, monkeypatch):
    """`volume_bytes` SUMMED every `VTK/fluid/*/internal.vtu`, so a workspace holding two time
    directories - a re-run, an export that died partway, a cellSet export beside a full one -
    priced the published artifact as the two of them added together. `_slab`'s whole trigger is
    that number against a ceiling, so an inflated one cuts a slab out of a volume that fits."""
    import meshpipeline.engines.bodyfit.runner as R

    foam = _Foam(tmp_path, export_bytes=300)
    monkeypatch.setattr(R, "_run", foam)
    stale = tmp_path / "VTK" / "fluid" / "case_old"          # an older, finished export
    stale.mkdir(parents=True)
    (stale / "internal.vtu").write_bytes(b"x" * 5_000)
    stale.with_suffix(".vtm").write_text("<VTKFile/>")

    out: dict = {"volume": None, "bbox": None}
    RA._volume(tmp_path, ["fluid"], bashrc="/dev/null", refused=False, cells=0,
               budget_left_s=None, out=out)

    assert out["volume"] == "VTK/fluid/case_0/internal.vtu", out
    assert out["volume_bytes"] == 300, (
        "the size is the sum of the tree, not the size of the artifact that was published")


def test_the_clip_route_names_itself_too(staged):
    """Both routes are recorded, because `report["review"]` is how the NEXT run's reader knows
    which one ran without inferring it from a path shape."""
    out, mesh, _ws = staged(bytes_on_disk=5_528_209_020, child_cells=7_000_000)

    assert out["volume_slab_route"] == RA.SLAB_ROUTE_CLIP, out
    assert mesh.clipped_with is not None
    assert RA.SLAB_ROUTE_CLIP != RA.SLAB_ROUTE_SET


def test_a_slab_is_never_clipped_a_second_time(tmp_path, monkeypatch):
    """The direct route may publish above the aim when the file's READ size is still inside the
    home side's hard ceiling. `_slab` triggers on exactly that comparison, so without this guard
    the one measured overshoot turns straight back into the 2,290 s read being removed."""
    vol = "VTK/fluid/coolant_slab_0/internal.vtu"
    (tmp_path / vol).parent.mkdir(parents=True)
    (tmp_path / vol).write_bytes(b"v")
    monkeypatch.setitem(sys.modules, "meshpipeline.sandbox.backend",
                        _fake_pv(_Mesh(1, (0, 1, 0, 1, 0, 1)), blow_up=True))
    out = {"volume": vol, "volume_bytes": RA._slab_budget_bytes() + 1, "bbox": None,
           "volume_is_slab": True, "volume_slab_route": RA.SLAB_ROUTE_SET}

    RA._slab(tmp_path, out, thin_axis=2)

    assert out["volume"] == vol, out
    assert out["volume_slab_route"] == RA.SLAB_ROUTE_SET


def test_review_volume_is_told_the_sets_name_rather_than_left_to_alphabetical_luck(tmp_path):
    """`-cellSet` names the time directory after the SET, so both shapes are `<stem>_<n>` and
    `newest_time` reads either - but it CANNOT tell them apart: `time_index` ties both at 0 and the
    tie-break is ASCII name order, the "alphabetical luck" its own peer complains about."""
    for stem in ("case", RA.SLAB_SET):
        d = tmp_path / "VTK" / "fluid" / f"{stem}_0"
        d.mkdir(parents=True)
        (d / "internal.vtu").write_text(stem)
        d.with_suffix(".vtm").write_text("<VTKFile/>")

    assert RA.review_volume(tmp_path, cell_set=RA.SLAB_SET) == \
        f"VTK/fluid/{RA.SLAB_SET}_0/internal.vtu"
    # ...and a set that is not there is not answered for with somebody else's export
    assert RA.review_volume(tmp_path, cell_set="not_cut") is None
    assert RA.review_volume(tmp_path) is not None


def test_the_thin_axis_reads_the_bbox_shape_the_product_actually_writes():
    """A LATENT CRASH THAT WOULD HAVE LOST A FINISHED MESH'S REPORT. `_surface` stores
    `out["bbox"]` as `list(gmsh.model.getBoundingBox(-1, -1))` - six floats in
    (xmin, ymin, zmin, xmax, ymax, zmax) order - and this asked it for `.get("lo")`, which on a
    list raises AttributeError. The call sits OUTSIDE `_slab`'s try, nothing wraps `review_aids`
    in `runner._run_bodyfit_local`, and `write_report` runs after it. It was unreachable only
    because the caller always passes an int."""
    axis, why = RA._thin_axis_of([0.0, 0.0, 0.0, 0.1, 0.004, 0.001], None)
    assert axis == 0 and "longest extent" in why
    # the dict shape these tests use is still read
    assert RA._thin_axis_of({"lo": [0, 0, 0], "hi": [0.001, 0.1, 0.004]}, None)[0] == 1
    assert RA._thin_axis_of(None, None)[0] == 0


def test_the_caller_hands_over_the_coolants_own_cell_count(mesher):
    """`cells` is every region's added together and the slab is cut from the FLUID's, so they are
    two arguments. The metal is 49-51% of the delivered mesh by four independent bases, so handing
    the sum over would size the slab for twice the cells and halve its thickness for nothing."""
    import ast
    import inspect

    import meshpipeline.engines.bodyfit.runner as R
    src = inspect.getsource(R._run_bodyfit_local)
    call = next(n for n in ast.walk(ast.parse(src.lstrip()))
                if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "review_aids")
    kw = {k.arg for k in call.keywords}
    assert "fluid_cells" in kw and "cells" in kw, kw
    assert "FLUID_REGION" in inspect.getsource(R._fluid_cells_for_review), (
        "the coolant's zone is named, not globbed")


def test_the_coolants_count_is_the_one_the_layer_pass_DELIVERED():
    """AND `report["zones"]` ON ITS OWN IS A FLOOR ON EVERY PLAN THAT ASKS FOR LAYERS.

    It is read at runner.py:542, in the stage loop at `st.name == ZONES_STAGE` (runner.py:522),
    because
    `splitMeshRegions -overwrite` takes `constant/polyMesh/cellZones` with it. But `native.stages`
    emits `Stage("zones")` (native.py:225) BEFORE `Stage("splitMeshRegions")` (native.py:233) and
    every `addLayers.<zone>` AFTER the split (native.py:251), and the layer pass extrudes INTO the
    fluid - 211,328 -> 255,104 cells on this chain's own geometry. Sized from the floor, the slab
    narrates a whole-interior size that is wrong and can take the "it fits" early-out for an
    interior that does not fit.
    """
    import meshpipeline.engines.bodyfit.runner as R

    zones = {"zones": {"fluid": 211_328, "solid": 203_000}}
    assert R._fluid_cells_for_review(zones, {}) == 211_328, "the coolant's own zone, not the sum"

    added = {"addLayers.fluid": ("Initial mesh : cells:211328 faces:1 points:1\n"
                                 "Layer mesh : cells:255104 faces:2 points:2\n"
                                 "Finished meshing without any errors\n")}
    assert R._fluid_cells_for_review(zones, added) == 255_104, (
        "the slab would be sized from the coolant's count BEFORE the layers went into it")

    # a layer pass that reached no verdict leaves the floor, which is what there is
    assert R._fluid_cells_for_review(zones, {"addLayers.fluid": "FOAM FATAL ERROR\n"}) == 211_328
    # ...and a zones read that failed is 0, which stands the slab route down rather than guessing
    assert R._fluid_cells_for_review({"zones": {"why": "no cellZones anywhere"}}, {}) == 0


def test_the_consumers_of_mesh_paths_volume_follow_the_new_path(mesher):
    """THE PATH CHANGED, SO THE CONSUMERS ARE EXECUTED AGAINST IT rather than argued about.

    `finalize` lifts `report["review"]["volume"]` into `write_manifest`, which puts it through
    `manifest._published_volume` - the guard that refuses a directory and refuses a path that is
    not a file, after job 0ff6f9e5 published a path `return_scope` had already unlinked. Then
    `render_adapter.build_backend` stats it against VOLUME_READ_CEILING_BYTES. Neither parses the
    shape of the path, and the viewer never opens it at all: `bodyfit/viewer.py` does not contain
    the word, and the regions it draws come from `render/boundary_index`.
    """
    from meshpipeline.engines.manifest import _published_volume
    from meshpipeline.sandbox.render_adapter import VOLUME_READ_CEILING_BYTES

    out, _foam, _s, ws = mesher(sizes=(11_000_000,), export_bytes=800_000_000)

    assert _published_volume(ws, out["volume"]) == out["volume"], (
        "the manifest would publish no volume for the path this route writes")
    assert out["volume_bytes"] <= VOLUME_READ_CEILING_BYTES, (
        "build_backend sets volume=None above the ceiling and says so in a log nobody reads")


def test_the_slab_is_still_prunable_on_the_way_home(mesher):
    """`return_scope.OPTIONAL_GLOBS` is ("VTK/**/internal.vtu",) and it has to keep matching: it is
    how an archive that will not fit its ceiling gets home at all. It matched the clip route's
    `VTK/coolant_slab/internal.vtu` and it matches this route's `VTK/fluid/<set>_0/internal.vtu`.

    AND THE RESIDUAL IS NAMED HERE because nothing else can see it: the prune gives files up
    largest-first, so the 2.56 GB whole interior always went before the slab. There is no larger
    candidate any more. What makes that rarer rather than worse is that the archive is about
    2.5 GB smaller before the prune is ever consulted.
    """
    from meshpipeline.engines.return_scope import OPTIONAL_GLOBS

    out, _foam, _s, ws = mesher(sizes=(11_000_000,))

    hits = [p.relative_to(ws).as_posix() for g in OPTIONAL_GLOBS for p in ws.glob(g)]
    assert out["volume"] in hits, (hits, OPTIONAL_GLOBS)


def test_the_public_entry_point_carries_the_coolants_cell_count_through(tmp_path, monkeypatch,
                                                                       caplog):
    """END TO END THROUGH `review_aids`, because the plumbing is where a new argument gets lost.

    `_surface` is stubbed: it is the REQUIRED artifact and is pinned by its own file, it needs a
    boundary index and gmsh, and what is under test here is that `fluid_cells` reaches `_volume`
    and that `report["seconds"]` still prices every pass with the route recorded beside it.
    """
    import logging

    import meshpipeline.engines.bodyfit.runner as R

    foam = _Foam(tmp_path, sizes=(11_000_000,), export_bytes=800_000_000)
    monkeypatch.setattr(R, "_run", foam)
    monkeypatch.setitem(sys.modules, "meshpipeline.sandbox.backend",
                        _fake_pv(_Mesh(1, (0, 1, 0, 1, 0, 1)), blow_up=True))

    def _fake_surface(ws, found, *, budget_left_s, out):
        out["surface"] = "mesh.msh"
        out["bbox"] = [0.0, 0.0, 0.0, 0.1, 0.004, 0.001]

    monkeypatch.setattr(RA, "_surface", _fake_surface)

    with caplog.at_level(logging.INFO, logger=RA.__name__):
        out = RA.review_aids(tmp_path, ["fluid", "solid"], bashrc="/dev/null",
                             cells=69_313_632, fluid_cells=35_253_389, thin_axis=2)

    assert out["volume"] == f"VTK/fluid/{RA.SLAB_SET}_0/internal.vtu", out
    assert out["volume_slab_route"] == RA.SLAB_ROUTE_SET
    assert foam.full_exports == [], "review_aids did not pass the coolant's own cell count down"
    secs = out["seconds"]
    assert {"surface", "volume", "slab", "total"} <= set(secs), secs
    assert {"slab_set", "slab_export"} <= set(secs), secs
    assert secs["slab"] <= secs["volume"], (
        "the pyvista fallback ran as well as the export it was meant to replace")
    assert any("never written" in r.getMessage() for r in caplog.records), \
        [r.getMessage() for r in caplog.records]
# =============================================================================================
# AND THE CLIP RUNS IN A CHILD, WHICH IS WHY THE BEACON KEEPS PULSING THROUGH IT.
#
# WHAT HAPPENED, 2026-12-14, job 743e489f: a 69,313,632-cell two-region mesh (`report["zones"]`:
# fluid 35,253,389 and solid 34,060,243) finished an 8,311.8 s chain, reached `_slab` with the
# coolant's whole 35,253,389-cell interior on disk, and `clip_box(crinkle=True)` took the
# interpreter for 2,273.7 s to keep 23,766,801 of those cells. A VTK call holds the GIL for its
# whole length and `runtime/mesh_runner._beacon` is a Python THREAD in that same interpreter, so
# for those 37.9 min nothing went out: no pulse, and - because a clip in this process writes no log
# - no movement in `_output_mark` either. The mesh was never at risk, `cloud_run_client` having
# asked the VM whether it was still RUNNING before destroying anything; what was lost was 37.9 min
# of an hour-long upload-to-viewer target under a live line reading "exporting the mesh for the
# viewer", which was both stale and wrong. (The 69,704,256 and the "23,766,801-cell coolant" this
# comment used to carry are both wrong: that run's own log says cells:69313632 at `Initial mesh`
# and at `Snapped mesh`, and 23,766,801 is what the slab KEPT.)
#
# AND A CHILD DOES NOT MAKE IT SHORTER. `EXPORT_TIMEOUT_S` is 7,200 s and the clip took 2,273.7 s,
# so the clock below never fires on this run and the 37.9 min are still spent - they are survivable
# and named instead of silent. The route that takes them off the clock is `_slab_direct`, above.
#
# THE FIRST ANSWER WAS A CEILING IN CELLS AND IT WAS THE WRONG ONE. `_slab` cannot be reached below
# about 12.4 M cells (902,089,932 B of budget at 72.75 B a cell) and 12.4 M cells is about 1,195 s
# of clipping at this route's measured 96.4 us - which IS the 1,200 s window the ceiling was
# derived to stay inside. The trigger and the guard crossed, so 2,400,000 refused every input the
# route can ever be handed and took six of the tests above with it.
#
# MEASURED HERE, on this box, on a real 512,000-cell interior (9,791,066 B) written by real
# pyvista, with the product's own beacon asked for a pulse every 20 ms beside it. Three runs of
# each, back to back, 2026-12-14:
#
#     the clip in a child (the product)       1.53 / 1.40 / 1.34 s     75 / 68 / 66 pulses
#     the same read and crinkle clip          0.97 / 0.92 / 0.87 s      3 /  3 /  3 pulses
#     in this process (what it replaces)
#     the same clip with no beacon at all     0.91 / 0.92 / 0.93 s      -
#
# 3 pulses of a due 45 is a frozen thread, and that is the control: without it, 66-75 would only be
# evidence that this test box is fast. The third row is why the 3 is the thread and not the clock:
# the beacon costs the in-process clip nothing measurable, it simply cannot run. (The 90 and 4 this
# table used to carry are a third set of figures nobody can reproduce; these are three runs of the
# script that produced them, and the test below measures the first two rows through the product's
# OWN beacon, in that order.)
# =============================================================================================

#: 80^3 = 512,000 cells. Big enough that a pyvista read and clip of it is seconds rather than
#: milliseconds - which is what makes "the thread kept running" a measurement - and small enough
#: that the file is 9.8 MB and the unit tier stays a unit tier.
SLAB_GRID_N = 80
#: How often the thread under test is asked to do something. The product's own beacon is 15 s
#: (`mesh_runner.BEACON_EVERY_S`) against a 1,200 s window, which is the same ratio an order of
#: magnitude slower; the beacon takes both intervals as arguments for exactly this.
SLAB_TICK_S = 0.02


def _real_interior(tmp_path, n=SLAB_GRID_N):
    """A REAL `internal.vtu`, written by REAL pyvista, so the child has real work to do.

    `_Mesh` above fakes the mesh because the arithmetic is what those tests are about. Here the
    point is the GIL, which only a real VTK call holds, so nothing in this one is faked.
    """
    import pyvista as pv

    d = tmp_path / "VTK" / "fluid" / "case_0"
    d.mkdir(parents=True, exist_ok=True)
    grid = pv.ImageData(dimensions=(n + 1, n + 1, n + 1), spacing=(1.0 / n, 1.0 / n, 1.0 / n))
    p = d / "internal.vtu"
    grid.cast_to_unstructured_grid().save(str(p))
    return p


def _pulses_during(ws, fn, monkeypatch):
    """Run `fn` with the product's OWN beacon thread pulsing beside it, and return what it sent.

    THE REAL `_beacon` AND NOT A TICKER, because the claim is about that thread and not about
    threads: it reads `_output_mark` and `mesher_stage.read_stage` every `every_s`, and publishes
    through `gcs_exchange.upload_progress`, which is the one thing stubbed here (it would otherwise
    talk to a bucket). Its intervals are arguments, so the only thing scaled is the clock.
    """
    from meshpipeline.adapters.mesh_execution import gcs_exchange as GX
    from meshpipeline.runtime import mesh_runner as MR

    pulses: list = []
    monkeypatch.setattr(GX, "upload_progress", lambda uri, payload: pulses.append(dict(payload)))
    stop = threading.Event()
    th = threading.Thread(target=MR._beacon, args=(str(ws), "gs://nowhere/out", stop),
                          kwargs={"every_s": SLAB_TICK_S, "pulse_s": SLAB_TICK_S}, daemon=True)
    th.start()
    try:
        time.sleep(5 * SLAB_TICK_S)
        first = len(pulses)
        started = time.monotonic()
        got = fn()
        took = time.monotonic() - started
        during = pulses[first:]
    finally:
        stop.set()
        th.join(5.0)
    return took, during, got


def test_the_beacon_keeps_pulsing_because_the_clip_is_in_a_child(tmp_path, monkeypatch):
    """THE CLAIM OF THE CHANGE, measured end to end and against its own control.

    Nothing here is stubbed but the upload: a real interior on disk, the product's `_slab`, a real
    child process, a real pyvista read, a real crinkle clip, a real save, and the real
    `mesh_runner._beacon` thread in this process throughout.

    WHAT THE FOUR ASSERTIONS ARE FOR, in order: that a slab came out at all; that it is whole
    voxels (so `volume_slab_cells` is cells and not clip fragments); that the beacon pulsed MANY
    times across a clip that took seconds; that it pulsed many times MORE than it does across the
    same work done in this process, which is the only thing that makes the count evidence rather
    than a note about how fast this box is.
    """
    src = _real_interior(tmp_path)
    out = {"volume": "VTK/fluid/case_0/internal.vtu", "volume_bytes": 5_528_209_020, "bbox": None}

    took, during, _ = _pulses_during(tmp_path, lambda: RA._slab(tmp_path, out, thin_axis=2),
                                     monkeypatch)

    assert out.get("volume_is_slab") is True, out.get("volume_why")
    assert out["volume_slab_cells"] % SLAB_GRID_N ** 2 == 0, (
        f"{out['volume_slab_cells']:,} cells is not a whole number of {SLAB_GRID_N}x"
        f"{SLAB_GRID_N} layers, so the clip cut cells open instead of crinkling")
    assert took >= 0.3, f"the clip took {took:.2f} s, too little to say anything about pulses"
    assert len(during) >= 20, (
        f"the beacon pulsed {len(during)} times in {took:.2f} s of clipping, asked every "
        f"{SLAB_TICK_S} s - so the thread was not running and the clip still holds this GIL")
    assert any(p.get("key") == "slab" for p in during), (
        f"no pulse named the stage the clip is: {[p.get('key') for p in during]}")
    assert during[-1]["progress_at"] > during[0]["progress_at"], (
        "the output mark never moved, so the worker was told alive and NOT alive-and-moving - "
        "which is what contracts/progress_clock makes the difference between")

    # THE CONTROL: the same read and the same crinkle clip, in THIS process, which is what `_slab`
    # did until today. Without this the count above says nothing - a fast box pulses a lot.
    from meshpipeline.sandbox.backend import pv

    def in_this_process():
        got = pv.read(str(src))
        box = list(got.bounds[:4]) + [0.4, 0.6]
        return int(got.clip_box(box, invert=False, crinkle=True).n_cells)

    took2, during2, cells2 = _pulses_during(tmp_path, in_this_process, monkeypatch)
    assert cells2 > 0 and took2 >= 0.3, (cells2, took2)
    assert len(during) >= 3 * max(1, len(during2)), (
        f"the child let the beacon pulse {len(during)} times in {took:.2f} s where the same work "
        f"in this process let it pulse {len(during2)} times in {took2:.2f} s - the two are too "
        "close for the child to be what is keeping the thread alive")


def test_the_child_writes_the_log_this_chains_own_watch_reads(staged):
    """A PULSE IS NOT PROGRESS, and the log is the difference.

    `_beacon` publishes `progress_at` from `_output_mark`, which globs `*.log`, `*/*.log`, `log.*`
    and `*/log.*` under the workspace, and `contracts/progress_clock` is what makes that - not the
    pulse - the job's progress: a mesher that is alive but stuck moves nothing. A clip in this
    process wrote no log at all, so on 2026-12-14 the mark sat still for 38 min AND
    `mesher_stage.read_stage`, which picks the newest log by mtime, went on reading a foamToVTK log
    that had already finished.

    THE NAME IS `log.<stage>` AND THAT IS THIS CHAIN'S CONVENTION (`native.Stage.log_name`), AND
    THAT IS ALL IT IS. This used to say `reviewSlabClip.log` "would be read as a tool called log
    and name nothing", which the code refutes: `read_stage` takes the tool from the first dotted
    field after "log" for `log.x` and from the STEM for `x.log`, so both spellings resolve to the
    tool `reviewSlabClip`, and `_output_mark` globs both. The "log" trap is the one `read_stage`
    already handles - the stem of `log.reviewSlabClip` IS "log", which is why that branch does not
    use the stem. The assertions below are therefore about the entry in `mesher_stage._TOOLS` and
    about the log existing and moving, which is what actually carries the stage.
    """
    from meshpipeline.engines.mesher_stage import read_stage
    from meshpipeline.runtime.mesh_runner import _output_mark

    _out, _mesh, ws = staged(bytes_on_disk=5_528_209_020, child_cells=7_000_000)

    log = ws / RA.SLAB_CLIP_LOG
    assert RA.SLAB_CLIP_LOG.startswith("log."), RA.SLAB_CLIP_LOG
    assert log.is_file(), sorted(p.name for p in ws.iterdir())
    assert RA.SLAB_CLIP_LOG in [name for name, _size, _at in _output_mark(str(ws))], (
        "the clip's log is not one of the files the beacon watches for movement")
    assert len(log.read_text(encoding="utf-8").splitlines()) >= 3, (
        "one line is one movement: the mark has to move while the clip works, not once at the end")
    said = read_stage(ws) or {}
    assert said.get("tool") == "reviewSlabClip" and said.get("key") == "slab", said
    assert "slab" in str(said.get("label") or "").lower(), said


def test_the_clip_is_handed_to_our_own_interpreter_with_m_and_a_task_on_disk(staged):
    """`cad/fluid_volume.run_bounded`'s shape, asserted rather than described.

    The argv matters twice: `sys.executable` is what makes the child this venv rather than whatever
    `python` resolves to inside an OpenFOAM environment, and the literal `"-m", "<module>"` is what
    `tests/unit/hygiene/test_reference_integrity.py` scans the shipped tree for and imports, so a
    module renamed out from under this call is caught there rather than on a customer's run.
    """
    _out, mesh, ws = staged(bytes_on_disk=5_528_209_020, child_cells=7_000_000)

    assert len(mesh.child_calls) == 1, mesh.child_calls
    argv = mesh.child_calls[0]["argv"]
    assert argv[0] == sys.executable, argv
    assert argv[1:3] == ["-m", "meshpipeline.engines.bodyfit.review_aids"], argv
    assert argv[3:] == [str(ws / RA.SLAB_CLIP_TASK), str(ws / RA.SLAB_CLIP_ANSWER)], argv

    # THE CHILD NEEDS NOTHING BUT THESE, which is why a child is cheap here: both ends of the work
    # are already files on the disk.
    assert json.loads((ws / RA.SLAB_CLIP_TASK).read_text(encoding="utf-8")) == {
        "src": str(ws / "VTK" / "fluid" / "case_0" / "internal.vtu"),
        "dest": str(ws / RA.SLAB_DIR / "internal.vtu"),
        "log": str(ws / RA.SLAB_CLIP_LOG),
        "axis": 2, "budget": RA._slab_budget_bytes(), "size": 5_528_209_020}
    answered = json.loads((ws / RA.SLAB_CLIP_ANSWER).read_text(encoding="utf-8"))
    assert answered["slab_cells"] == 7_000_000 and answered["cells"] == 4_000_000, answered


def test_this_process_never_opens_the_interior_itself_any_more():
    """A STRUCTURAL ASSERTION, said as what it is: the only way to state the ABSENCE of a call.

    Everything else in this file proves what the clip does; this proves where it is not done.
    `_slab`'s one try is around the `_clip_in_child` call and exists for the REPORT, not for the
    clip - the child's failures arrive as an answer - so a read that crept back in here would be
    caught by nothing behavioural in the file while being exactly the defect it was written for.

    READ OFF THE SYNTAX TREE AND NOT OFF THE TEXT, because the text of both functions quotes the
    call each is about: a grep for the name matches the comment that explains why the name is not
    there, which is the comment this repository writes everywhere.
    """
    import ast
    import inspect
    import textwrap

    def calls_of(fn):
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
        got = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        got |= {f"{n.value.id}.{n.attr}" for n in ast.walk(tree)
                if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)}
        got |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        return got

    here = calls_of(RA._slab)
    for forbidden in ("pv.read", "clip_box", "meshpipeline.sandbox.backend"):
        assert forbidden not in here, (
            f"_slab calls {forbidden} again, so the interior is being opened in the very process "
            "the beacon thread lives in")
    # ...and the child is where they went, so this is a MOVE and not a deletion.
    there = calls_of(RA._clip_child)
    assert {"pv.read", "clip_box", "meshpipeline.sandbox.backend"} <= there, sorted(there)


def test_the_clip_child_is_bounded_by_the_export_ceiling_and_by_what_the_run_has_left():
    """THE ONE BOUND ON THE CLIP, now that a cell ceiling is gone.

    The same pair `_volume` gives the export in this same pass, for this same artifact, stated once
    in `foam_export_times.EXPORT_TIMEOUT_S` - "A CEILING AND NOT A BUDGET ... an export allowed its
    own 7,200 s after a chain that had already spent the budget is an export that finishes after
    the VM is deleted".
    """
    from meshpipeline.engines.foam_export_times import EXPORT_TIMEOUT_S

    assert RA._slab_clip_allow(None) == float(EXPORT_TIMEOUT_S), (
        "a caller with no run to be bounded by still gets the ceiling")
    assert RA._slab_clip_allow(EXPORT_TIMEOUT_S * 3) == float(EXPORT_TIMEOUT_S)
    assert RA._slab_clip_allow(12.0) == 12.0, "what the run has left is the tighter of the two"
    assert RA._slab_clip_allow(-5.0) == 0.0, "a spent budget is zero and never a negative timeout"


def test_what_the_run_has_left_is_what_the_child_is_given(staged):
    out, mesh, _ws = staged(bytes_on_disk=5_528_209_020, child_cells=7_000_000, budget_left_s=12.0)

    assert out.get("volume_is_slab") is True, out.get("volume_why")
    assert mesh.child_calls[0]["timeout"] == 12.0, mesh.child_calls


def test_a_run_whose_budget_is_spent_cuts_nothing_and_says_which_resource_ran_out(staged):
    """Said as the resource it is, like `_volume`'s own branch one level up: the mesh is on the
    disk and what ran out is the run's time, which a reader has to be able to tell from a clip
    that broke."""
    out, mesh, ws = staged(bytes_on_disk=5_528_209_020, budget_left_s=0.0)

    assert mesh.child_calls == [], "a clip was started with no time left to finish it in"
    assert out.get("volume_is_slab") is None
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu", (
        "the whole interior must stay the published artifact when no slab was cut")
    assert "budget was spent" in out["volume_why"], out["volume_why"]
    assert not (ws / RA.SLAB_CLIP_TASK).exists(), "a child that never ran was still asked for"


def test_the_slab_pass_is_handed_what_the_run_has_left_and_not_the_whole_budget(tmp_path,
                                                                               monkeypatch):
    """The budget is recomputed between the passes, because the first two may have spent it."""
    seen: dict = {}

    def fake_slab(ws, out, *, thin_axis, budget_left_s=None):
        seen["thin_axis"], seen["budget_left_s"] = thin_axis, budget_left_s

    monkeypatch.setattr(RA, "_surface", lambda ws, found, *, budget_left_s, out: None)
    monkeypatch.setattr(RA, "_volume", lambda *a, **k: None)
    monkeypatch.setattr(RA, "_slab", fake_slab)

    RA.review_aids(tmp_path, [], bashrc="", budget_left_s=900.0, thin_axis=1)
    assert seen["thin_axis"] == 1
    assert 0.0 < seen["budget_left_s"] <= 900.0, seen

    RA.review_aids(tmp_path, [], bashrc="", budget_left_s=None, thin_axis=1)
    assert seen["budget_left_s"] is None, (
        "None is unbounded BY THE RUN, which every caller outside the pipeline wants")


def test_a_child_that_times_out_is_not_fatal_and_leaves_no_half_slab(staged):
    """A KILL MID-`save` IS A NEW STATE, and it is the one thing a child adds that the in-process
    clip did not have: `subprocess.run(timeout=)` stops the clip wherever it had got to and
    pyvista's `save` is not atomic. The bytes go, because `return_scope.OPTIONAL_GLOBS` matches
    that path and would otherwise offer a truncated picture of a mesh to a customer's archive."""
    out, _mesh, ws = staged(bytes_on_disk=5_528_209_020, child="timeout", budget_left_s=7.0)

    assert out.get("volume_is_slab") is None
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu"
    assert "7 s" in out["volume_why"] and "still on disk" in out["volume_why"], out["volume_why"]
    assert not (ws / RA.SLAB_DIR).exists(), (
        "the slab the clip never finished writing is still on the disk")


def test_a_child_that_cannot_be_started_at_all_is_not_fatal(staged):
    """No memory to fork with, no interpreter, a bad argv: an OSError out of `subprocess.run`
    itself, which is a different thing from a clip that ran and failed and is fixed somewhere
    else."""
    out, _mesh, _ws = staged(bytes_on_disk=5_528_209_020, child="nospawn")

    assert out.get("volume_is_slab") is None
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu"
    assert "could not be started" in out["volume_why"], out["volume_why"]
    assert "still on disk" in out["volume_why"], out["volume_why"]


def test_a_child_that_dies_without_an_answer_is_not_fatal_and_names_its_log(staged):
    """OOM-killed, segfaulted, SIGKILLed: no traceback and no answer, so the only account left is
    what it wrote - which is why the reason names the log rather than claiming to know more."""
    out, _mesh, _ws = staged(bytes_on_disk=5_528_209_020, child="noanswer")

    assert out.get("volume_is_slab") is None
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu"
    assert "without writing an answer" in out["volume_why"], out["volume_why"]
    assert RA.SLAB_CLIP_LOG in out["volume_why"], out["volume_why"]


def test_a_child_that_says_it_saved_a_slab_that_is_not_there_publishes_nothing(staged):
    """THE PUBLISHED SIZE IS READ HERE AND NOT TAKEN FROM THE ANSWER, because this process is the
    one that publishes the path and a reviewer opens the FILE. Publishing a path that is not a file
    is job 0ff6f9e5 exactly: `manifest._published_volume` then publishes None over it and the
    review refuses for want of an artifact."""
    out, _mesh, _ws = staged(bytes_on_disk=5_528_209_020, child="lies")

    assert out.get("volume_is_slab") is None
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu"
    assert "is not a file" in out["volume_why"], out["volume_why"]


def test_an_answer_that_parses_and_means_nothing_loses_no_report(staged):
    """NOTHING WRAPS THIS PASS, which is why a coercion is a correctness property and not taste.

    `review_aids` has no try around `_slab`, `runner._run_bodyfit_local` has none around
    `review_aids`, and `write_report` runs after both - so a `float()` over whatever a damaged
    answer put in `box` would lose the report of a FINISHED MESH over a number about a picture of
    it. That is `_thin_axis_of`'s own lesson on this same path, reached from the other side: there
    `out["bbox"]` arrived as a list and was asked for `.get("lo")`, and it was unreachable only
    because the caller always passed an int.
    """
    out, _mesh, _ws = staged(bytes_on_disk=5_528_209_020, child="garbage")

    assert out.get("volume_is_slab") is None
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu"
    assert out["volume_why"], "a slab that was not published has to say why"
    assert "volume_slab_box" not in out, out.get("volume_slab_box")


def test_the_clip_now_prices_itself_instead_of_being_priced_by_subtraction(staged):
    """The 2,290 s this whole change is argued from was never measured directly - it is a block
    total less two logged passes. The next run states its own."""
    out, _mesh, _ws = staged(bytes_on_disk=5_528_209_020, child_cells=7_000_000)

    assert isinstance(out.get("volume_slab_clip_seconds"), float), out
    assert out["volume_slab_clip_seconds"] >= 0.0


def test_no_ceiling_in_cells_can_refuse_this_route_any_more():
    """WHY THE 2,400,000 WENT, as arithmetic rather than as a change of mind.

    `_slab` returns early unless the interior is over `_slab_budget_bytes()`, and the whole-interior
    export costs `EXPORT_BYTES_PER_CELL` - so the SMALLEST interior that can reach the clip at all
    is about 12.4 M cells. At this route's own measured 96.4 us a cell that is about 1,195 s of
    clipping, against the 1,200 s `cloud_run_client.WAIT_STALL_S` gives a silent machine. The
    trigger threshold and any ceiling derived from that window therefore CROSS: a ceiling there
    cannot admit anything, so it is a kill switch and not a guard. What bounds the clip instead is
    a clock on the child, which measures rather than predicts.
    """
    from meshpipeline.adapters.mesh_execution.cloud_run_client import WAIT_STALL_S

    assert not hasattr(RA, "SLAB_CLIP_CEILING_CELLS"), (
        "a ceiling in cells is back on the one route whose own trigger threshold crosses it")
    smallest = RA._slab_budget_bytes() / RA.EXPORT_BYTES_PER_CELL
    assert 12.0e6 < smallest < 12.8e6, f"{smallest:,.0f} cells"
    costs = smallest * RA.SLAB_CLIP_US_PER_CELL * 1e-6
    assert costs > 0.95 * WAIT_STALL_S, (
        f"the smallest interior that reaches the clip costs {costs:,.0f} s against a "
        f"{WAIT_STALL_S} s window - if that is no longer true, a ceiling in cells is worth "
        "re-deriving and this test is the place the arithmetic is kept")
    assert RA.SLAB_CLIP_US_PER_CELL == 96.4, (
        "the rate is this route's own: 2,290 s over 23,766,801 cells on job 93e92d71, not the "
        "sibling's 26.1 us off three planes of a different mesh on a different box")


# =============================================================================================
# AND THE TWO GUARDS NOTHING ELSE WAS KEEPING.
#
# `_clip_in_child` answers a child that cannot be read and a child whose answer is not a record,
# and both branches survived mutation against 729 tests: delete either and the suite stayed green.
# They are not decoration. NOTHING WRAPS THIS PASS - `review_aids` has no try around `_slab`,
# `runner._run_bodyfit_local` has none around `review_aids`, and `write_report` runs after both -
# so a `json.loads` over a truncated answer or a `.get` over a list is the report of a FINISHED
# MESH lost for a number about a picture of it. The third test below is the same property one
# layer up, where `_slab` now keeps a guard of its own.
# =============================================================================================


def test_an_answer_that_cannot_be_read_at_all_is_a_reason_and_not_a_raise(staged):
    """A child that exits 0 and leaves an answer file that is not JSON: a write killed partway, a
    disk that lied, a child that printed over it. `json.loads` raises `ValueError` on it, inside
    the one function in this path that promises never to raise."""
    out, _mesh, _ws = staged(bytes_on_disk=5_528_209_020, child="unreadable")

    assert out.get("volume_is_slab") is None
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu"
    assert "could not be read" in out["volume_why"], out["volume_why"]
    assert RA.SLAB_CLIP_ANSWER in out["volume_why"], out["volume_why"]
    assert "still on disk" in out["volume_why"], out["volume_why"]


def test_an_answer_that_is_not_a_record_at_all_is_a_reason_and_not_a_raise(staged):
    """It parses, and it is a list. Every branch after the guard calls `.get` on it, so without
    the guard this is an `AttributeError` out of a pass nothing wraps - which is
    `_thin_axis_of`'s own lesson on this same path, reached from the other side."""
    out, _mesh, _ws = staged(bytes_on_disk=5_528_209_020, child="notadict")

    assert out.get("volume_is_slab") is None
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu"
    assert "not a record of what it cut" in out["volume_why"], out["volume_why"]
    assert "list" in out["volume_why"], out["volume_why"]


def test_a_clip_that_raises_out_of_the_child_runner_still_leaves_a_report(tmp_path, monkeypatch):
    """`_clip_in_child` PROMISES not to raise, and the promise is not the guard.

    The branches it does not cover are the ones nobody has thought of: a `MemoryError` on the
    parent's own side of the fork, an `ImportError` from a module reloaded under it, a
    `KeyboardInterrupt`'s cousins. `_slab` is wrapped by nothing and `write_report` runs after it,
    so one of those loses the report of a mesh that took 2 h 18 min to build. The clock on the
    pass is still recorded, because what was spent was spent.
    """
    def boom(*_a, **_kw):
        raise MemoryError("not enough memory to fork")

    monkeypatch.setattr(RA, "_clip_in_child", boom)
    out = {"volume": "VTK/fluid/case_0/internal.vtu", "volume_bytes": 5_528_209_020, "bbox": None}

    RA._slab(tmp_path, out, thin_axis=2)       # must not raise

    assert out.get("volume_is_slab") is None
    assert out["volume"] == "VTK/fluid/case_0/internal.vtu", (
        "a clip that could not be run must leave the interior that IS on disk named")
    assert "MemoryError" in out["volume_why"], out["volume_why"]
    assert "still on disk" in out["volume_why"], out["volume_why"]
    assert isinstance(out.get("volume_slab_clip_seconds"), float), out


def test_the_published_count_is_read_off_the_clips_own_file_too(staged):
    """THE FILE'S COUNT AND NOT THE CUTTER'S, on this route as on the direct one.

    `volume_slab_cells` is narrated to a reviewer as the cells they are looking at, so it is read
    off the artifact they open - `_vtu_cells`, one 64 KiB read of the opening `<Piece>`. The
    child's `slab_cells` is its in-memory count from BEFORE the save, and a save killed at 60% of
    its bytes leaves that number true and the file short. This stub makes the two disagree and
    asserts which one is published.

    IT ALSO PINS THE QUOTE STYLE. The clip route saves with pyvista, which writes
    `NumberOfCells="..."`; foamToVTK writes `NumberOfCells='...'`. With the single-quoted pattern
    that stood in `SLAB_VTU_CELLS_RE` this read as a file that states nothing at all.
    """
    out, _mesh, ws = staged(bytes_on_disk=5_528_209_020, child="miscount",
                            child_cells=7_000_000)

    assert out.get("volume_is_slab") is True, out.get("volume_why")
    assert out["volume_slab_cells"] == MISCOUNT_CELLS, (
        f"{out.get('volume_slab_cells')} is the clip child's own count and not the published "
        "file's")
    assert "volume_slab_cells_why" not in out, out.get("volume_slab_cells_why")
    assert f"{MISCOUNT_CELLS:,} cells" in out["volume_why"], out["volume_why"]
    head = (ws / out["volume"]).read_bytes()[:RA.SLAB_VTU_HEAD_BYTES]
    assert b'NumberOfCells="' in head and b"NumberOfCells='" not in head, head[:200]


def test_a_clip_slab_whose_file_states_no_count_publishes_the_childs_and_says_so(staged):
    """AND IT IS NOT A REFUSAL, which is where this parts company with `_slab_direct`.

    There a file that states no count falls back to the whole interior, which the home side can
    open. Here the fallback IS the whole interior and it is the file nobody can open, so refusing
    would cost the review its only artifact. The child's number is published and a key says it is
    the child's. (`_Mesh.save` writes no header at all, which is this state exactly.)
    """
    out, _mesh, _ws = staged(bytes_on_disk=5_528_209_020, child_cells=7_000_000)

    assert out.get("volume_is_slab") is True, out.get("volume_why")
    assert out["volume_slab_cells"] == 7_000_000
    assert "does not state its own cell count" in out["volume_slab_cells_why"], out
