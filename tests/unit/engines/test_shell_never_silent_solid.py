# Responsibility: Verify that a shell asked for is never silently a solid (8 Dec, a 10-plate 1.5 m assembly asked as a
# 4 mm shell came back as an 11.6M-element solid with no word why): the shell mesh's clock stops it only on a stall
# or at a hard backstop while it is still moving (SHMESH-21h), asks a child past its faces to finish the mesh as it
# stands (SHMESH-21i), a stop by the clock never reads the part again (SHELL-26/59 are for real refusals), and the
# reason a solid was delivered is the first line of the closing message and of the Mesh report (SHSTAGE-7b); a shell
# run is never told "Not applied (your settings): "Shell mesh."" (STD-5b).
# Boundaries: no gmsh run except the one T-joint of the re-read test; the clock's helpers on a temp watch folder.
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from meshpipeline.engines.gmsh import shell_adapter as sa


def _watch(tmp_path: Path, step: str = "mending elements outside the limits") -> Path:
    d = tmp_path / "watch"
    d.mkdir()
    (d / "gmsh.out").write_text("Info: Done meshing 2D\n")
    (d / sa.BEAT_FILE).write_text(json.dumps({"step": step, "in": ["_mesh_path_made", "mend"],
                                               "spent": {"meshing the faces": 600.0, step: 300.0}}))
    return d


def test_a_shell_mesh_still_moving_at_its_limit_goes_on_and_a_stalled_one_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(sa, "_CLOCK", {**sa._CLOCK, "allowed": 900.0, "t0": time.monotonic(), "outer": None})
    monkeypatch.delenv(sa.SHELL_CAP_ENV, raising=False)
    d, seen = _watch(tmp_path), {}
    sa._moved_note(d, seen)
    more = sa._still_moving(d, seen, 900.0)
    assert more == sa.PAST_LIMIT_STEP_S and sa._CLOCK["allowed"] == 900.0 + more
    # nothing moved for longer than STALL_S: stopped, and the words name the step and why
    seen["moved_at"] = time.monotonic() - sa.STALL_S - 1
    assert sa._still_moving(d, seen, 900.0) == 0.0 and seen["why_stopped"] == "stalled"
    words = sa._stopped_in_words(d, seen)
    assert "mending elements outside the limits" in words and "nothing moved" in words
    assert "the longest step was meshing the faces" in words


def test_no_clock_stops_a_mesh_that_keeps_moving_only_the_runs_hard_cap_does(tmp_path, monkeypatch):
    # SHMESH-21h/21j (9 Dec: a 4-times backstop threw away a 5,111-face mesh still moving at 65 minutes): no backstop
    monkeypatch.setattr(sa, "_CLOCK", {**sa._CLOCK, "allowed": 100.0, "t0": time.monotonic(), "outer": None})
    monkeypatch.delenv(sa.SHELL_CAP_ENV, raising=False)
    d, seen = _watch(tmp_path), {}
    total = 0.0
    for _ in range(1000):
        sa._moved_note(d, seen)
        seen["moved_at"] = time.monotonic()
        got = sa._still_moving(d, seen, 100.0)
        assert got > 0
        total += got
    assert total == pytest.approx(1000 * sa.PAST_LIMIT_STEP_S) and "why_stopped" not in seen
    # the runner's hard cap: past the faces, FINISH_GRACE_S of it is kept for the mesh as it stands
    monkeypatch.setenv(sa.SHELL_CAP_ENV, f"{time.time() + sa.END_MARGIN_S + sa.FINISH_GRACE_S + 0.5:.3f}")
    assert sa._still_moving(d, seen, 100.0) == 0.0 and seen["why_stopped"] == "cap"
    assert "most time it can give" in sa._stopped_in_words(d, seen)


def test_a_crawl_is_progress_far_under_its_own_earlier_pace_for_several_windows(tmp_path, monkeypatch):
    n = sa.CRAWL_WINDOWS
    assert not sa.crawling([100.0] * 5)
    assert sa.crawling([100.0, 80.0] + [1.0] * n)
    assert not sa.crawling([100.0, 80.0] + [1.0] * (n - 1) + [20.0])      # (it picked up again)
    assert not sa.crawling([0.0] * (n + 2))                                # (nothing earlier: a stall, not a crawl)
    state: dict = {}
    t = 0.0
    for c in [0, 100, 200, 300, 301, 302, 303]:
        crawl = sa._rate_note(state, c, t)
        t += sa.CRAWL_WINDOW_S
    assert crawl and state["windows"][:3] == [100.0, 100.0, 100.0]
    # in the parent: a crawling step is stopped, said
    monkeypatch.setattr(sa, "_CLOCK", {**sa._CLOCK, "allowed": 900.0, "t0": time.monotonic(), "outer": None})
    monkeypatch.delenv(sa.SHELL_CAP_ENV, raising=False)
    d, seen = _watch(tmp_path), {}
    sa._moved_note(d, seen)
    seen["crawling"] = True
    assert sa._still_moving(d, seen, 900.0) == 0.0 and seen["why_stopped"] == "crawled"
    assert "earlier pace" in sa._stopped_in_words(d, seen)


@pytest.mark.parametrize("why", ["finish", "stalled"])
def test_a_running_optional_step_is_stopped_where_it_is_and_named(tmp_path, monkeypatch, why):
    # SHMESH-21i/21j: the step the mesh is in is stopped AT ONCE (9 Dec: the run's stop came while a single long
    # clean-up step ran, which never looked at the ask to finish - the whole mesh was thrown away)
    import signal
    import threading

    from meshpipeline.engines import shell_quality

    d = _watch(tmp_path)
    monkeypatch.setattr(sa, "_WATCH_DIR", [str(d)])
    monkeypatch.setattr(sa, "_RUN", {**sa._RUN, "end": None, "cut": False})
    monkeypatch.setattr(sa, "STALL_S", 0.5)
    old = signal.signal(signal.SIGUSR1, sa._on_cut)
    monkeypatch.setitem(sa._GOV, "handler", True)
    sa._step_reset()
    try:
        assert sa._post_step("taking in flat triangles at the edges", optional=True)
        if why == "finish":
            (d / sa.FINISH_FILE).touch()

        def beat() -> None:
            for _ in range(40):
                time.sleep(0.1)
                sa._govern(time.monotonic())

        threading.Thread(target=beat, daemon=True).start()
        t0 = time.monotonic()

        def long_step() -> str:
            while time.monotonic() - t0 < 20.0:
                if why == "finish":
                    shell_quality.TICK[0] += 1      # (still moving: only the ask to finish stops it)
                time.sleep(0.01)
            return "finished"

        assert sa._opt_call(long_step) is None and time.monotonic() - t0 < 10.0
        assert sa._opt_call(lambda: "never") is None        # (the rest of the step is not run)
        assert sa._UNFINISHED == ["taking in flat triangles at the edges"]
        line = sa.unfinished_words(sa._UNFINISHED, sa._UNFINISHED_WHY)
        assert ("delivered as it stands" in line) is (why == "finish")
        assert ("nearly stopped making progress" in line) is (why == "stalled")
        # the next step goes on as usual
        assert sa._post_step("checking the bands round the holes") and sa._opt_call(lambda: 7) == 7
    finally:
        signal.signal(signal.SIGUSR1, old)
        sa._step_reset()


def test_a_child_past_its_faces_is_asked_once_to_finish_and_one_on_its_faces_is_not(tmp_path, monkeypatch):
    monkeypatch.setattr(sa, "_CLOCK", {**sa._CLOCK, "allowed": 900.0, "t0": time.monotonic(), "outer": None})
    monkeypatch.delenv(sa.SHELL_CAP_ENV, raising=False)
    d, seen = _watch(tmp_path), {}
    assert sa._finish_now(d, seen) == sa.FINISH_GRACE_S and (d / sa.FINISH_FILE).exists()
    assert sa._finish_now(d, seen) == 0.0
    (tmp_path / "f").mkdir()
    faces = _watch(tmp_path / "f", "meshing the faces")
    assert sa._finish_now(faces, {}) == 0.0 and not (faces / sa.FINISH_FILE).exists()


def test_asked_to_finish_the_optional_steps_are_left_and_named(tmp_path, monkeypatch):
    d = _watch(tmp_path)
    monkeypatch.setattr(sa, "_WATCH_DIR", [str(d)])
    monkeypatch.setattr(sa, "_RUN", {**sa._RUN, "end": time.monotonic() + 600, "cut": False})
    sa._UNFINISHED.clear()
    assert sa._post_step("pairing triangles into quads", optional=True) is True
    (d / sa.FINISH_FILE).touch()
    assert sa._post_step("walking triangles into quads", optional=True) is False
    assert sa._post_step("checking the bands round the holes") is True      # (a step that keeps the mesh valid)
    assert sa._UNFINISHED == ["walking triangles into quads"] and sa._RUN["cut"] is True
    line = sa.unfinished_words(sa._UNFINISHED)
    assert "delivered as it stands" in line and "walking triangles into quads" in line
    sa._UNFINISHED.clear()


def test_a_stop_by_the_clock_is_not_a_geometry_failure():
    from meshpipeline.engines import shell_run as sr

    stopped = sa._PastLimit(sa.past_limit_words(900.0, {"planned": 116324}))
    assert sr.past_limit(stopped)
    wrapped = ValueError("x")
    wrapped.__cause__ = stopped
    assert sr.past_limit(wrapped)
    assert not sr.past_limit(ValueError("gmsh could not close the boundary of 5 faces in turn (SHMESH-11c)"))


def test_a_shell_stopped_by_its_clock_is_not_read_again(tmp_path, monkeypatch):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests import shell_fixtures as sf

    from meshpipeline.cad import midsurface as ms
    from meshpipeline.engines import shell_run as sr

    step = sf.write_step(sf._fuse(sf._box(0, 0, 0, 200, 100, 3), sf._box(0, 0, 3, 5, 100, 20)), tmp_path / "p.step")
    reads, real_extract = [], ms.extract_file

    def counted(*a, **kw):
        reads.append(kw)
        return real_extract(*a, **kw)

    def stopped(out, **kw):
        raise sa._PastLimit(sa.past_limit_words(900.0, {"planned": 116324}))

    monkeypatch.setattr(ms, "extract_file", counted)
    monkeypatch.setattr(sa, "mesh_run", stopped)
    rec = sr.run(tmp_path / "ws", step, mm_per_unit=1.0)
    # read ONCE (the 8 Dec run read it three times, each stopped by the same clock)
    assert len(reads) == 1 and rec["made"] is False and "plates_left_out" not in rec
    assert rec["words"].startswith("No shell mesh was made: ") and "15 minutes" in rec["words"]


def _shell_ws(tmp_path: Path, made: bool = False) -> Path:
    ws = tmp_path / "job"
    ws.mkdir()
    why = ("the shell mesh (about 116,324 elements planned) ran for its 15 minutes and was stopped before it made a "
           "whole mesh; a larger element size makes a smaller mesh that finishes sooner (SHMESH-21)")
    (ws / "shell_run.json").write_text(json.dumps({"made": made, "why": why}))
    return ws


def test_a_said_shell_delivered_as_a_solid_says_why_first_in_the_message_and_the_report(tmp_path):
    # SHSTAGE-7b: the reason is the FIRST line of the closing message (the chat says it) and of the Mesh report
    from meshpipeline.application import final_result as FR
    from meshpipeline.application.pipeline_run import _asked_not_made
    from meshpipeline.render.mesh_report import mesh_report_html

    ws = _shell_ws(tmp_path)
    lead = _asked_not_made({"openfoam_workspace": str(ws)}, delivered=True)
    assert lead and lead[0].startswith("No shell mesh was made: the shell mesh")
    assert lead[0].endswith("A solid mesh is delivered instead.")
    fr = FR.build_final_result(job_id="j", owner_id="o", status=FR.TerminalStatus.succeeded, engine="gmsh",
                               purpose="fea_static", dimensionality="3d", approved_snapshot_id="s",
                               executor_success=True, reviewer_verdict="PASS", failed_gate="", api_failure="",
                               attempts=1, attempts_max=3, required_ready=True, delivered_types=["mesh"],
                               optional_warnings=[])
    fr = FR.with_lead(fr, lead)
    assert FR.FinalResult.from_dict(fr.to_dict()).lead == lead
    msg = FR.render_message(fr)
    first = msg.splitlines()[0]
    assert first.startswith("No shell mesh was made:") and "solid mesh is delivered instead" in first
    assert "SHMESH" not in msg
    html = mesh_report_html({"surface": {"fea": {"lead": lead[0], "summary": "11,600,000 tetrahedra, a solid mesh",
                                                  "check": {"outcome": "pass"}}}})
    head = html.split("<header>", 1)[1]
    assert head.index("No shell mesh was made") < head.index('class="verdict pass"') and "SHMESH" not in head


def test_nothing_is_said_first_when_no_shell_was_asked_or_the_shell_is_the_result(tmp_path):
    from meshpipeline.application.pipeline_run import _asked_not_made
    from meshpipeline.engines import shell_run as sr

    assert _asked_not_made({"openfoam_workspace": str(tmp_path)}, delivered=True) == []
    ws = _shell_ws(tmp_path, made=True)
    (ws / "quality.json").write_text(json.dumps({"fea": {"shell": True}}))
    assert sr.asked_not_made(ws) == ""
    # no mesh at all: the reason, with no word of a solid
    (ws / "quality.json").unlink()
    (ws / "shell_run.json").write_text(json.dumps({"made": False, "why": "it could not be made"}))
    assert sr.asked_not_made(ws, delivered=False) == "No shell mesh was made: it could not be made."


@pytest.mark.parametrize(("quote", "here", "said"), [
    ("Shell mesh.", "shell", True), ("Use shell elements", "mixed", True), ("shell mesh", "solid", False),
    ("Solid tets", "solid", True), ("Shell mesh with 4 mm elements", "shell", False),
    ("Shell mesh for the brackets", "shell", False)])
def test_the_kind_of_mesh_the_run_is_is_never_told_as_not_applied(quote, here, said):
    from meshpipeline.engines import meshing_standard as MS

    assert MS.kind_said_here(quote, here) is said


def test_a_shell_run_is_not_told_its_shell_setting_was_not_applied():
    from meshpipeline.engines import mesh_requirements as MR
    from meshpipeline.engines import meshing_standard as MS

    settings = {**MR.section("used", requirements={"rows": []}), "elsewhere": ["Shell mesh."]}
    notes = MR.section("none")
    shell = MS.lines(settings, notes, {"rows": []}, here="shell")
    solid = MS.lines(settings, notes, {"rows": []}, here="solid")
    assert not any("Shell mesh." in w for w in shell)
    assert any(w.startswith("Not applied (your settings)") and "Shell mesh." in w for w in solid)


def test_a_clean_layout_far_finer_than_the_size_typed_is_refused_face_by_face():
    # SHMESH-139b (lv_boss, 8 Dec: 5 mm asked, its groove floor came out at 1.4 mm on the clean layout where today's
    # route holds 4.3 mm): the faces made far finer than both the first mesh and the size asked are counted
    first = {1: (4.31, 80), 9: (5.1, 944), 3: (4.5, 112)}
    clean = {1: (1.37, 585), 9: (5.2, 832), 3: (2.9, 299)}
    share, fine = sa._size_drop(first, clean, 5.0)
    assert fine == [1] and share == pytest.approx(585 / (585 + 832 + 299)) and share > sa.SIZE_HOLD_ELEMENTS
    # a hole or bend that was already fine in the first mesh is no drop; nor a face near the size asked
    share2, fine2 = sa._size_drop({1: (1.5, 80), 9: (5.1, 944)}, {1: (1.37, 585), 9: (4.0, 832)}, 5.0)
    assert fine2 == [] and share2 == 0.0


def test_the_median_edge_is_measured_on_the_model_mesh():
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("sq")
        s = gmsh.model.occ.addRectangle(0, 0, 0, 20, 20)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMin", 2.0)
        gmsh.option.setNumber("Mesh.MeshSizeMax", 2.0)
        gmsh.option.setNumber("Mesh.RecombineAll", 1)
        gmsh.model.mesh.generate(2)
        med, n = sa._median_edge(gmsh, [s], count=True)
        assert 1.6 < med < 2.4 and n > 50
        assert sa._face_medians(gmsh, [s])[s][1] == n
    finally:
        gmsh.finalize()


def test_a_mesh_stalled_after_its_faces_is_delivered_as_it_stands_with_the_steps_left_named(tmp_path, monkeypatch):
    # SHMESH-21h/21i end to end on a small T-joint: the clock runs out while the faces are meshed (still moving: it
    # goes on), then a clean-up step after the faces stalls - the child is asked to finish, and the mesh is delivered
    # as it stands, the steps it left named
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests import shell_fixtures as sf

    from meshpipeline.cad import midsurface as ms
    from meshpipeline.engines import shell_quality

    out = tmp_path / "t"
    ms.extract_file(sf.write_step(sf.t_joint(), tmp_path / "t.step"), out, mm_per_unit=1.0)
    for k, v in (("MESH_DEADLINE_S", 1.0), ("PRICE_FACTOR", 1e-6), ("STALL_S", 3.0), ("BEAT_S", 0.2),
                 ("PAST_LIMIT_STEP_S", 0.5), ("FACE_WATCH_POLL", 0.2), ("FINISH_GRACE_S", 60.0),
                 ("BEST_SO_FAR", False)):
        monkeypatch.setattr(sa, k, v)
    monkeypatch.delenv(sa.SHELL_CAP_ENV, raising=False)
    real, slept = shell_quality.relax_past, []

    def slow(*a, **kw):
        if not slept:
            slept.append(1)
            time.sleep(30.0)            # (a step after the faces that does not move)
        return real(*a, **kw)

    monkeypatch.setattr(shell_quality, "relax_past", slow)
    t0 = time.monotonic()
    # (triangles asked: the steps after the relaxing - turning edges, taking in caps - are there to be left)
    mesh, applied = sa.mesh_run(out, mm_per_unit=1.0, requirements={"sizes": {"global_mm": 5.0}, "limits": [],
                                                                  "rows": [], "kind": {"shell": "triangles"}})
    left = (applied.get("quality") or {}).get("unfinished") or {}
    assert mesh.n_elements > 0 and "easing the nodes into place" in (left.get("steps") or []), applied.get("quality")
    assert left.get("rule") in ("SHMESH-21i", "SHMESH-21j") and time.monotonic() - t0 < 30.0
    assert any("delivered as it stands" in n or "nearly stopped making progress" in n for n in mesh.notes)
    assert (applied.get("quality") or {}).get("step_s", {}).get("meshing the faces") is not None


def test_all_faces_meshed_still_moving_at_the_runs_hard_cap_the_shell_is_delivered(tmp_path, monkeypatch):
    # The 9 Dec case exactly: 5,111 of 5,111 faces meshed, a single long clean-up step (taking in flat triangles at the
    # edges) still moving when the run's stop came - the shell is delivered as it stands (made), the steps left named
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    from tests import shell_fixtures as sf

    from meshpipeline.engines import shell_quality
    from meshpipeline.engines import shell_run as sr

    step = sf.write_step(sf.t_joint(), tmp_path / "t.step")
    for k, v in (("MESH_DEADLINE_S", 1.0), ("PRICE_FACTOR", 1e-6), ("BEAT_S", 0.2), ("PAST_LIMIT_STEP_S", 0.5),
                 ("FACE_WATCH_POLL", 0.2), ("FINISH_GRACE_S", 10.0), ("BEST_SO_FAR", False), ("END_MARGIN_S", 0.0)):
        monkeypatch.setattr(sa, k, v)
    in_step = tmp_path / "in_step"

    def still_moving(*a, **kw):
        in_step.touch()
        t0 = time.monotonic()
        while time.monotonic() - t0 < 120.0:       # (moving all the while: its work count keeps rising)
            shell_quality.TICK[0] += 1
            time.sleep(0.01)
        raise AssertionError("the step was not stopped")

    monkeypatch.setattr(shell_quality, "absorb_caps", still_moving)
    # the run's hard cap comes while that step runs (room for the mesh as it stands, then no more)
    monkeypatch.setattr(sa, "_cap_room", lambda: 11.0 if in_step.exists() else 1e6)
    t0 = time.monotonic()
    rec = sr.run(tmp_path / "ws", step, mm_per_unit=1.0,
                 requirements={"sizes": {"global_mm": 5.0}, "limits": [], "rows": [], "kind": {"shell": "triangles"}})
    left = (rec.get("quality") or {}).get("unfinished") or {}
    assert rec["made"] is True and rec["elements"] > 0, rec.get("why")
    assert "taking in flat triangles at the edges" in left.get("steps", []) and left.get("rule") == "SHMESH-21i"
    assert "taking in flat triangles at the edges" in rec["words"] and time.monotonic() - t0 < 100.0


def test_the_runner_follows_a_bodys_clock_two_levels_down(tmp_path):
    # SHMESH-21k: an assembly's bodies are meshed in <ws>/<surface folder>/body_<n>/ - their clocks are read there
    started = time.time()
    body = tmp_path / "shell" / "body_3"
    body.mkdir(parents=True)
    (body / sa.CLOCK_FILE).write_text(json.dumps({"end": started + 500.0}))
    assert body / sa.CLOCK_FILE in sa.clock_files(tmp_path)
    end = sa.outer_end(started, 100.0, 1000.0, tmp_path)
    assert end == pytest.approx(started + 500.0 + sa.END_MARGIN_S)


def _surface_moving(tmp_path, monkeypatch, *, moving_s: float, cap_room):
    """The surface route (surface_run.run, as said_shell sends a surface file) on a small bracket, its flat-triangle
    step kept moving for `moving_s` in the mesh's own child, with the mesh's clock at 1 s."""
    import os

    from tests import surface_fixtures as sx

    from meshpipeline.engines import shell_quality, surface_run

    for k, v in (("MESH_DEADLINE_S", 1.0), ("PRICE_FACTOR", 1e-6), ("BEAT_S", 0.2), ("PAST_LIMIT_STEP_S", 0.5),
                 ("FACE_WATCH_POLL", 0.2), ("FINISH_GRACE_S", 10.0), ("BEST_SO_FAR", False), ("END_MARGIN_S", 0.0)):
        monkeypatch.setattr(sa, k, v)
    here, real = os.getpid(), shell_quality.absorb_caps
    in_step = tmp_path / "in_step"

    def moving(*a, **kw):
        if os.getpid() == here:                     # (the surface run's own pass after the mesh: as it is)
            return real(*a, **kw)
        in_step.touch()
        t0 = time.monotonic()
        while time.monotonic() - t0 < moving_s:     # (moving all the while: its work count keeps rising)
            shell_quality.TICK[0] += 1
            time.sleep(0.01)
        return real(*a, **kw)

    monkeypatch.setattr(shell_quality, "absorb_caps", moving)
    monkeypatch.setattr(sa, "_cap_room", lambda: cap_room(in_step))
    ws = tmp_path / "surface"
    ws.mkdir()
    # (triangles asked: the flat-triangle step has triangles to work on)
    return surface_run.run(ws, sx.write_step(sx.bracket(), ws / "part.step"), mm_per_unit=1.0, thickness_mm=1.2,
                           said_shell=True, requirements={"sizes": {"global_mm": 5.0}, "limits": [], "rows": [],
                                                          "kind": {"shell": "triangles"}})


def test_the_surface_route_never_stops_a_moving_mesh_at_its_clock(tmp_path, monkeypatch):
    # the air spring (9 Dec): a surface run lost its whole mesh to the shell mesh's 15-minute clock on a loaded
    # machine - on the surface route too, a mesh still moving past its clock goes on to the end of its step
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    t0 = time.monotonic()
    rec = _surface_moving(tmp_path, monkeypatch, moving_s=8.0, cap_room=lambda _p: 1e6)
    assert rec["made"] is True and rec["elements"] > 0, rec.get("why")
    assert time.monotonic() - t0 > 8.0                  # (the step ran its whole 8 s, eight times the clock)
    assert not (rec.get("quality") or {}).get("unfinished")


def test_the_surface_route_delivers_the_mesh_as_it_stands_at_the_runs_hard_cap(tmp_path, monkeypatch):
    pytest.importorskip("OCP.BRepPrimAPI")
    pytest.importorskip("gmsh")
    t0 = time.monotonic()
    rec = _surface_moving(tmp_path, monkeypatch, moving_s=120.0,
                          cap_room=lambda p: 11.0 if p.exists() else 1e6)
    left = (rec.get("quality") or {}).get("unfinished") or {}
    assert rec["made"] is True and rec["elements"] > 0, rec.get("why")
    assert "taking in flat triangles at the edges" in left.get("steps", []) and left.get("rule") == "SHMESH-21i"
    assert time.monotonic() - t0 < 100.0
