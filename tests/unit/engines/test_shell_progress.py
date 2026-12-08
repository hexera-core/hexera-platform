# Responsibility: Verify a shell or surface run says what it is doing while it runs - its steps in plain words with
#                 their numbers - and that the worker waiting on it carries them to the run's stream: the build's
#                 start and a line per step. No frame of the mesh so far is written, stored or pointed to.
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import numpy as np
import pytest

from meshpipeline.contracts import mesh_progress
from meshpipeline.engines import mesher_stage
from meshpipeline.engines import shell_progress as P


@pytest.fixture(autouse=True)
def _fresh():
    P._HERE.clear()
    P._HERE.update(ws=None, t0=None, noted_at=0.0)
    yield
    P._HERE.clear()
    P._HERE.update(ws=None, t0=None, noted_at=0.0)


def _grid(nx: int = 4, ny: int = 3, *, trias: int = 0):
    """A flat nx x ny grid of quads in mm, its first `trias` quads split into two triangles each."""
    xs, ys = np.meshgrid(np.arange(nx + 1, dtype=float), np.arange(ny + 1, dtype=float))
    xyz = np.column_stack([xs.ravel() * 10.0, ys.ravel() * 10.0, np.zeros(xs.size)])
    q = []
    for j in range(ny):
        for i in range(nx):
            a = j * (nx + 1) + i
            q.append([a, a + 1, a + nx + 2, a + nx + 1])
    quads = np.array(q[trias:], dtype=np.int64).reshape(-1, 4)
    t = []
    for a, b, c, d in q[:trias]:
        t += [[a, b, c], [a, c, d]]
    tri = np.array(t, dtype=np.int64).reshape(-1, 3)
    return SimpleNamespace(xyz=xyz, quads=quads, trias=tri, n_elements=len(quads) + len(tri))


def _steps(ws) -> list[dict]:
    return mesher_stage.read_steps(ws)[0]


# # the run's own notes

def test_a_process_that_is_not_a_run_writes_nothing(tmp_path):
    P.step("midsurface")
    P.first_mesh(_grid())
    P.quality_pass(1, _grid(), [], [])
    assert not any((tmp_path / f).exists() for f in (mesher_stage.STEPS_FILE, mesher_stage.STAGE_FILE))
    assert not P.active()


def test_each_step_is_noted_in_order_with_its_own_numbers(tmp_path):
    P.start(tmp_path)
    P.step("midsurface")
    P.step("sizing", "Setting the element sizes: about 2,430 elements planned")
    P.step("shell_faces", n=93, of=93, unit="faces")
    got = _steps(tmp_path)
    assert [s["key"] for s in got] == ["midsurface", "sizing", "shell_faces"]
    assert got[1]["words"] == "Setting the element sizes: about 2,430 elements planned"
    assert (got[2]["n"], got[2]["of"], got[2]["unit"]) == (93, 93, "faces")
    # the newest is also the stage now, for the readers that look only at that
    assert mesher_stage.read_noted(tmp_path)["key"] == "shell_faces"


def test_steps_are_read_on_from_where_the_last_look_stopped(tmp_path):
    P.start(tmp_path)
    P.step("midsurface")
    first, at = mesher_stage.read_steps(tmp_path)
    P.step("writing")
    with open(tmp_path / mesher_stage.STEPS_FILE, "a") as fh:
        fh.write('{"key": "half')                    # a line still being written
    second, at2 = mesher_stage.read_steps(tmp_path, at)
    assert [s["key"] for s in first] == ["midsurface"]
    assert [s["key"] for s in second] == ["writing"]
    assert mesher_stage.read_steps(tmp_path, at2) == ([], at2)


def test_a_count_is_noted_at_most_every_couple_of_seconds_but_its_end_always(tmp_path):
    P.start(tmp_path)
    for n in range(10):
        P.count("shell_faces", n, 40, "faces")
    P.count("shell_faces", 40, 40, "faces")
    assert [s.get("n") for s in _steps(tmp_path)] == [0, 40]


def test_mesh_words_say_elements_and_the_quad_share():
    assert P.mesh_words(_grid(10, 10)) == "100 elements, 100% quads"
    assert P.mesh_words(_grid(10, 10, trias=4)) == "104 elements, 92% quads"
    assert P.mesh_words(_grid(2, 1, trias=2)) == "4 elements, all triangles"
    assert P.mesh_words(SimpleNamespace(n_elements=0, quads=[])) == "no elements"


def test_the_first_mesh_is_said_and_no_picture_of_it_is_written(tmp_path):
    # the viewer shows a mesh only once it is delivered (2026-12-07): no frame of the mesh so far, ever
    P.start(tmp_path)
    P.first_mesh(_grid())
    P.mesh_made(_grid(), 2, kept=True)
    assert _steps(tmp_path)[0]["words"] == "First mesh done: 12 elements, 100% quads"
    assert not (tmp_path / "mesh_preview.json").exists()
    assert not any(hasattr(P, name) for name in ("preview", "frame_payload", "PREVIEW_FILE"))


def test_a_better_mesh_is_said_and_a_mesh_tried_only_moves_the_count(tmp_path):
    P.start(tmp_path)
    P.mesh_made(_grid(), 2, kept=True)
    P.mesh_made(_grid(), 3, kept=False)
    got = _steps(tmp_path)
    assert got[0]["key"] == "shell_better"
    assert got[0]["words"] == "Mesh 2 is the best so far: 12 elements, 100% quads"
    assert (got[1]["key"], got[1]["n"], got[1]["unit"]) == ("shell_trying", 3, "meshes made")


def test_the_quality_passes_say_when_they_stop_in_minutes_into_the_run(tmp_path):
    P.start(tmp_path)
    P._HERE["t0"] = time.time() - 300.0                # five minutes in
    P.quality_begins(time.monotonic() + 34.5 * 60.0)   # 34 and a half more: by 40 (rounded up)
    assert _steps(tmp_path)[-1]["words"] == "Using the time left for more quality passes (until about 40 min into creating the mesh)"


def test_pass_words_name_the_first_figure_still_past_its_limit():
    deg = "\N{DEGREE SIGN}"
    line = {"name": "worst warpage", "bound": 15.0, "deg": True, "kind": "aim"}
    assert (P.pass_words(2, line, {"worst": 18.24, "n": 38}, 9412)
            == f"Quality pass 2: worst warpage 18.2{deg}, 99.5% of elements within 15{deg}")
    # a worst just past a round line is not rounded onto it
    corner = {"name": "largest quad corner angle", "bound": 135.0, "deg": True}
    assert f"135.0{deg}, " in P.pass_words(3, corner, {"worst": 135.04, "n": 1}, 5000)
    assert (P.pass_words(4, {"name": "solver", "kind": "solver"}, {"n": 3}, 100)
            == "Quality pass 4: 3 elements still past the solver's limits")
    assert P.pass_words(5, None, None, 100) == "Quality pass 5: every figure inside its limit"
    aspect = {"name": "largest aspect ratio", "bound": 5.0, "deg": False}
    assert P.pass_words(1, aspect, {"worst": 7.123, "n": 10}, 1000).endswith("7.12, 99% of elements within 5")


def test_quick_passes_are_said_at_most_every_few_seconds_and_the_last_always(tmp_path):
    P.start(tmp_path)
    line = [{"name": "worst warpage", "bound": 10.0, "deg": True}]
    for k, worst in enumerate((19.0, 18.0, 17.0, 16.7), start=1):
        P.quality_pass(k, _grid(), line, [{"past": True, "worst": worst, "n": 1}])
    P.quality_end()
    said = [s["words"] for s in _steps(tmp_path) if s["key"] == "shell_quality"]
    assert len(said) == 2
    assert said[0].startswith("Quality pass 1: worst warpage 19.0")
    assert said[1].startswith("Quality pass 4: worst warpage 16.7")


def test_a_pass_that_reads_as_the_last_one_said_is_not_said_again(tmp_path, monkeypatch):
    # WORD-tmp3 (S05-02: passes 5 to 13 each said "worst warpage 30.3°, 99.3% within 10°"): the same figures are no
    # news - only the last is said when the passes stop, whatever the clock
    monkeypatch.setattr(P, "PASS_EVERY_S", 0.0)
    P.start(tmp_path)
    line = [{"name": "worst warpage", "bound": 10.0, "deg": True}]
    for k, worst in enumerate((35.7, 30.3, 30.3, 30.3, 30.3), start=1):
        P.quality_pass(k, _grid(), line, [{"past": True, "worst": worst, "n": 1}])
    P.quality_end()
    said = [s["words"] for s in _steps(tmp_path) if s["key"] == "shell_quality"]
    assert [w.split(":")[0] for w in said] == ["Quality pass 1", "Quality pass 2", "Quality pass 5"], said


# # the waiting side

def test_the_relay_reports_each_step_once_in_order(tmp_path):
    (tmp_path / mesher_stage.STEPS_FILE).write_text('{"key": "stale"}\n')     # an earlier run's notes
    relay = P.Relay(tmp_path)
    got: list[dict] = []
    P.start(tmp_path)
    with mesh_progress.relaying(got.append):
        P.step("midsurface")
        for n in (0, 12, 40, 93):
            P.step("shell_faces", n=n, of=93, unit="faces")
        relay.poll()
        P.first_mesh(_grid())
        relay.poll()
        relay.poll()
    keys = [g.get("key") or "?" for g in got]
    assert keys == ["midsurface", "shell_faces", "shell_first"]
    assert got[1]["n"] == 93


def test_coalesced_keeps_the_newest_count_of_a_run_and_every_line():
    steps = [{"key": "a"}, {"key": "f", "n": 1}, {"key": "f", "n": 5}, {"key": "q", "words": "Quality pass 1"},
             {"key": "q", "words": "Quality pass 2"}, {"key": "f", "n": 9}]
    assert P.coalesced(steps) == [{"key": "a"}, {"key": "f", "n": 5}, {"key": "q", "words": "Quality pass 1"},
                                  {"key": "q", "words": "Quality pass 2"}, {"key": "f", "n": 9}]


class _Pub:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    async def amesh_stage(self, key, label, op_id=""):
        self.events.append(("stage", key))

    async def anarrate(self, kind, text, n=None, of=None, unit="", op_id=""):
        self.events.append(("narrate", kind, text, n, of, unit))

    async def amesh_partial(self, phase, object_key, op_id=""):
        self.events.append(("partial", phase, object_key))

    async def ameshing(self, engine, budget_s, estimate, op_id=""):
        self.events.append(("meshing", engine, budget_s))


def test_watched_starts_the_build_says_each_step_and_points_to_no_frame(tmp_path):
    pub = _Pub()
    frame = tmp_path / "frame.json"

    def _run_side() -> None:
        mesh_progress.beat()                        # a heartbeat before any step starts nothing
        mesh_progress.report({"key": "midsurface", "label": "midsurface"})
        mesh_progress.report({"key": "shell_faces", "label": "shell_faces", "n": 140, "of": 227, "unit": "faces"})
        frame.write_text('{"partial": true}')
        mesh_progress.report({"preview_path": str(frame)})
        mesh_progress.report({"key": "shell_first", "label": "shell_first",
                              "words": "First mesh done: 9,412 elements, 96% quads"})
        mesh_progress.report({"preview_path": str(frame)})

    async def _go() -> None:
        async with P.watched(tmp_path, pub, job_id="job-1", budget_s=2400, machine="Meshing on the mesh machine"):
            await asyncio.to_thread(_run_side)
            await asyncio.sleep(0.05)

    asyncio.run(_go())
    ev = pub.events
    assert ev[0] == ("narrate", "machine", "Meshing on the mesh machine", None, None, "")
    assert ev[1] == ("meshing", "gmsh", 2400)
    said = [e[2] for e in ev if e[0] == "narrate"][1:]
    assert said == ["Making the mid-surface", "Meshing the faces", "First mesh done: 9,412 elements, 96% quads"]
    faces = next(e for e in ev if e[0] == "narrate" and e[2] == "Meshing the faces")
    assert faces[3:] == (140, 227, "faces")
    # a frame an older run still writes is not published: the mesh is shown only once delivered
    assert not [e for e in ev if e[0] == "partial"], ev


def test_watched_without_a_publisher_is_only_the_block(tmp_path):
    async def _go() -> None:
        async with P.watched(tmp_path, None, job_id="j", budget_s=1):
            mesh_progress.report({"key": "midsurface", "label": "midsurface"})

    asyncio.run(_go())

