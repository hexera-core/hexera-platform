# Responsibility: Verify the loop stops whole-part restarts that do not pay (live job 0402ab09, 18 Dec: three full rebuilds of a valve housing, each worse than the first): after NO_GAIN_STOP rebuilds in a row that do not beat the best build, a build is refused unless it reworks spots on that build, and the turn delivers the best; a build's bad elements at known spots come back with the local fix named; Opus's own width for tiny faces (set_small_features width_mm) reaches the route and is said face by face.
# Boundaries: real gmsh builds on synthetic parts; recorded model replies (tests/unit/engineer/recorded.py); no database.
from __future__ import annotations

import asyncio
import json

import pytest

from meshpipeline.engineer import session as S
from meshpipeline.engineer.ports import Recorded, reply

gmsh_needed = pytest.mark.skipif(not __import__("importlib").util.find_spec("gmsh"), reason="gmsh")


def _said(eng: Recorded) -> str:
    return json.dumps([m for r in eng.requests for m in r[0] if m.get("role") == "tool"])


@gmsh_needed
def test_two_rebuilds_that_do_not_beat_the_best_stop_the_restarts(tmp_path):
    from tests.unit.engineer import synthetic_parts as SP
    from tests.unit.engineer.recorded import checker_passes, decide, derived, session
    cad = SP.two_blocks(tmp_path)
    line = {"id": "A1", "says": "blocks about 6 mm", "kind": "asked",
            "measure": {"what": "element_size", "where": ["all"]}, "target": 6.0, "tolerance_pct": 60}

    def size(mm):
        return ("set_size", {"where": ["all"], "size_mm": mm, "sources": {"size_mm": derived(f"try {mm} mm")}})
    eng = Recorded([
        reply(size(6.0), ("state_plan", {"message": "Blocks at about 6 mm.", "acceptance": [line]}), ("build", {})),
        reply(("look_views", {"show": ["iso"]}), decide("rebuild", "try 7 mm"), size(7.0), ("build", {})),            # meets A1, no nearer: no gain 1
        reply(("look_views", {"show": ["iso"]}), decide("rebuild", "try 8 mm"), size(8.0), ("build", {})),            # no gain 2
        reply(("look_views", {"show": ["iso"]}), decide("rebuild", "try 9 mm"), size(9.0), ("build", {})),            # a third restart: refused
        reply(("look_views", {"show": ["iso"]}), decide("deliver")),
    ], when_empty=reply(("report", {"message": "Delivered b1."})))
    s = session(tmp_path, cad, eng, checker_passes(), rebuilds=8, checker_sendbacks=8)
    out = asyncio.run(s.turn("blocks about 6 mm"))
    t = s.s["turns"][-1]
    assert t["builds"] == ["b1", "b2", "b3"], __import__("re").findall(r"refused[^}]{0,200}", _said(eng))
    assert "2 full rebuilds in a row did not beat b1" in _said(eng)
    assert "rework_region base=b1" in _said(eng)
    assert out.delivered == "b1"


def test_a_rework_on_the_best_build_is_let_through(tmp_path):
    # the guard reads the commands: a rework of the best build that the last build did not have passes it
    s = S.EngineerSession.__new__(S.EngineerSession)
    s.s = {"builds": {"b1": {"controls": []}, "b3": {"controls": [{"op": "size", "size_mm": 8}]}},
           "controls": [{"op": "size", "size_mm": 8}]}
    s.t = {"builds": ["b1", "b2", "b3"]}
    assert not s._reworks_best("b1")
    s.s["controls"].append({"op": "rework", "base": "b1", "tool": "improve_quality", "where": {"faces": ["F44"]}})
    assert s._reworks_best("b1")
    assert not s._reworks_best("b2")
    # the same rework already built is not a new local fix
    s.s["builds"]["b3"]["controls"] = list(s.s["controls"])
    assert not s._reworks_best("b1")


def test_the_tool_texts_point_at_the_local_fix_and_the_width():
    from meshpipeline.engineer import tools as T
    by = {t["function"]["name"]: t["function"] for t in T.ALL}
    assert "your own first fix when a build's bad elements are few" in by["rework_region"]["description"]
    assert "width_mm" in by["set_small_features"]["parameters"]["properties"]
    assert "CUSP-1" in by["set_small_features"]["description"]


@gmsh_needed
def test_the_engineers_width_merges_a_narrow_face_mesh9_alone_would_keep(tmp_path):
    import gmsh

    from meshpipeline.engineer.routes import gmsh_fea
    from meshpipeline.engines.gmsh import fea_tiny as TINY
    gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        occ = gmsh.model.occ
        box = occ.addBox(0, 0, 0, 20, 10, 5)
        strip = occ.addRectangle(0, 0, 5, 20, 0.5)                 # a 0.5 mm strip of the top face
        occ.fragment([(3, box)], [(2, strip)])
        occ.synchronize()
        loose = [(2, s) for _d, s in gmsh.model.getEntities(2) if not len(gmsh.model.getAdjacencies(2, s)[0])]
        if loose:
            occ.remove(loose, recursive=True)
            occ.synchronize()
        narrow = next(s for _d, s in gmsh.model.getEntities(2)
                      if abs(gmsh.model.getBoundingBox(2, s)[4] - 0.5) < 1e-6 and gmsh.model.getBoundingBox(2, s)[2] > 4.9)
        plan = TINY.cfd_plan(2.5)
        assert not TINY.active(TINY.plan_merges(gmsh, plan))                  # 0.5 mm is not under 0.5% of 2.5 mm
        got = TINY.plan_merges(gmsh, plan, width=1.0)
        assert narrow in got["faces"] and got["kept"] == []
        words = gmsh_fea._merge_words(1.0, got)
        assert f"F{narrow} (0.488 mm) into F{got['faces'][narrow]}" in words       # 2 x area / perimeter
        none = gmsh_fea._merge_words(0.2, TINY.plan_merges(gmsh, plan, width=0.2))
        assert "no face is narrower than 0.2 mm" in none
    finally:
        gmsh.finalize()


def test_kept_faces_are_said_with_why():
    from meshpipeline.engineer.routes import gmsh_fea
    words = gmsh_fea._merge_words(1.0, {"rows": [], "kept": [{"face": 29, "width_m": 0.497, "why": "it lies between "
                                                              "two parts"}]})
    assert "kept as drawn: F29 (0.497 mm, it lies between two parts)" in words


def test_merges_that_crash_the_mesher_are_built_again_as_drawn(tmp_path, monkeypatch):
    # local fix, never fatal (live job 0402ab09: gmsh died meshing faces under 1 mm merged): one more build, every
    # face as drawn, said in the row and the notes
    from meshpipeline.engineer.routes import gmsh_fea
    from meshpipeline.engineer.routes.base import BuildResult
    route = gmsh_fea.GmshFea.__new__(gmsh_fea.GmshFea)
    calls = []

    def once(run_dir, build_id, controls, *, stall_s):
        calls.append([dict(c) for c in controls])
        if len(calls) == 1:
            return BuildResult(build_id=build_id, ok=False, seconds=40.0, engine="gmsh",
                               error="the mesher stopped (exit -11): Meshing surface 100029 (Discrete surface)")
        return BuildResult(build_id=build_id, ok=True, seconds=60.0, engine="gmsh", elements=1000,
                           facts_path=str(tmp_path / "f.json"),
                           applied=[{"id": "C4", "op": "small_features", "done": True, "note": "0 narrow faces"}])
    monkeypatch.setattr(route, "_build_once", once)
    controls = [{"id": "C1", "op": "size", "size_mm": 2.5},
                {"id": "C4", "op": "small_features", "merge": True, "size": True, "width_mm": 1.0}]
    r = route.build(tmp_path, "b1", controls)
    assert r.ok and len(calls) == 2
    assert calls[1][1]["merge"] is False and calls[1][0] == controls[0]
    assert r.seconds == 100.0
    assert [a["id"] for a in r.applied] == ["C4"] and "as drawn" in r.applied[0]["note"]
    assert r.applied[0]["merged"] is False
    assert any("every face as drawn" in n for n in r.notes)
    # a stalled merged build is built again too; a failed build with no merge asked is not
    calls.clear()
    monkeypatch.setattr(route, "_build_once", lambda *a, **k: (calls.append(1), BuildResult(
        build_id="b2", ok=False, seconds=1.0, error="it made no progress for a long stretch"))[1])
    assert not route.build(tmp_path, "b2", controls).ok and calls == [1, 1]
    calls.clear()
    assert not route.build(tmp_path, "b3", controls[:1]).ok and calls == [1]


def test_on_the_shell_route_set_commands_are_refused_and_earlier_ones_named(tmp_path):
    # clean-out E11: a shell build dropped every set_* command and Opus was not told
    from meshpipeline.engineer import session as S
    s = S.EngineerSession(tmp_path / "run", purpose="fea", routes={}, engineer=None, checker=None)
    s.s["controls"] = [{"id": "C1", "op": "size", "size_mm": 2.0}, {"id": "C2", "op": "engine", "engine": "gmsh"}]
    assert S._not_for_shell(s.s["controls"]) == ["C1 size"]
    s.s["engine"] = "shell"
    got = s._add({"op": "size", "where": ["all"], "size_mm": 3.0})
    assert "refused" in got and "shell route" in got["refused"] and len(s.s["controls"]) == 2


def test_a_rework_whose_base_no_longer_matches_is_refused_before_a_rebuild_is_spent(tmp_path):
    # clean-out E5: it quietly became a full remesh; now Opus is told why and chooses
    from meshpipeline.engineer import session as S
    s = S.EngineerSession(tmp_path / "run", purpose="fea", routes={}, engineer=None, checker=None)
    s.s["engine"] = "gmsh"
    size = {"id": "C1", "op": "size", "where": ["all"], "size_mm": 2.0}
    s.s["builds"]["b1"] = {"ok": True, "controls": [size]}
    rework = {"id": "C2", "op": "rework", "base": "b1", "tool": "remesh_size", "where": {"faces": ["F1"]}}
    s.s["controls"] = [size, rework]
    assert s._rework_blocked() == ""
    s.s["controls"] = [{**size, "size_mm": 3.0}, rework]
    assert "commands changed since b1" in s._rework_blocked()
    s.s["controls"] = [size, {**rework, "base": "b7"}]
    assert "no mesh b7" in s._rework_blocked()
    # the engine declares it (EngineSpec.reworks_kept_base_for); the other routes say it themselves
    s.s["engine"] = "hexcore"
    assert s._rework_blocked() == ""
    from meshpipeline.engines.registry import engines_reworking_a_kept_base
    assert engines_reworking_a_kept_base("fea") == ["gmsh"] and engines_reworking_a_kept_base("cfd") == []


def test_set_exports_offers_only_the_formats_that_are_built():
    # clean-out E9: LS-DYNA .k, MED and CGNS were offered and then said not built
    from meshpipeline.engineer import tools as T
    from meshpipeline.engineer.controls import EXPORTS_BUILT
    by = {t["function"]["name"]: t["function"] for t in T.ALL}
    assert by["set_exports"]["parameters"]["properties"]["formats"]["items"]["enum"] == list(EXPORTS_BUILT)
