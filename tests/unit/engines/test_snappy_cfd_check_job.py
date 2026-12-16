# Responsibility: Verify the CFD simplification check's remote job (engines/snappy/cfd_check_job): its manifest, each case meshed by the product's snappy runner and solved when asked, the guard, the shared wall clock, and only numbers and logs sent back - and the mesh runner sending CFD_CHECK_ENGINE to it.
# Boundaries: the snappy runner and the guarded shell are faked; nothing is meshed or solved here.
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from meshpipeline.engines.snappy import cfd_check_job as J
from meshpipeline.engines.snappy import flow_check as F


def _case(ws: Path, name: str, *, flow: bool = False) -> Path:
    cd = ws / J.CASES / name
    (cd / "system").mkdir(parents=True)
    (cd / "system" / "controlDict").write_text("application snappyHexMesh;\n")
    if flow:
        F.write_flow_setup(cd, F.TestFlow(flow=(1.0, 0.0, 0.0), length_m=0.05))
    return cd


@pytest.fixture
def fakes(monkeypatch):
    """The product's snappy runner and guarded shell, faked: a mesh of `cells` cells written as a polyMesh, and a
    solve that writes simpleFoam's log and, for the forces command, the forces file."""
    seen: dict = {"meshed": [], "commands": []}

    def mesh(cd, *, bashrc, timeout):
        cd = Path(cd)
        seen["meshed"].append(cd.name)
        (cd / "constant" / "polyMesh").mkdir(parents=True, exist_ok=True)
        (cd / "constant" / "polyMesh" / "points").write_text("big")
        (cd / "VTK" / f"{cd.name}_0").mkdir(parents=True, exist_ok=True)
        (cd / "VTK" / f"{cd.name}_0" / "internal.vtu").write_text("big")
        (cd / "log.snappyHexMesh").write_text("ok")
        cells = seen.get("cells", {}).get(cd.name, 1000)
        return {"rc": 0 if cells else 1, "quality": {"cells": cells, "mesh_ok": bool(cells)}}

    def guarded(args, *, cwd, stdout, stderr, timeout, stall_s):
        cmd = args[-1]
        seen["commands"].append(cmd.split("&& ", 1)[-1])
        cd = Path(cwd)
        if "-postProcess" in cmd:
            d = cd / "postProcessing" / "forcesIncompressible(patches=(body))" / "230"
            d.mkdir(parents=True, exist_ok=True)
            (d / "force.dat").write_text("230 0.02 0.0 0.001 0 0 0 0.02 0 0.001\n")
        elif cmd.endswith("simpleFoam"):
            (cd / "log.simpleFoam").write_text("Time = 230\nSIMPLE solution converged in 230 iterations\nEnd\n")
            (cd / "230").mkdir(exist_ok=True)
        return subprocess.CompletedProcess(args, 0)
    monkeypatch.setattr("meshpipeline.engines.snappy.native._run_snappy_local", mesh)
    monkeypatch.setattr("meshpipeline.engines.snappy.native._rank_count", lambda: 1)
    monkeypatch.setattr("meshpipeline.sandbox.safe_exec.run_guarded", guarded)
    return seen


def test_the_manifest_names_each_rendered_case_and_its_test_flow(tmp_path):
    _case(tmp_path, "orig")
    _case(tmp_path, "pkg")
    J.pack(tmp_path, [{"name": "orig", "solve": True, "flow": (1, 0, 0), "length_m": 0.05, "re": 1e5},
                      {"name": "pkg", "solve": False}])
    m = json.loads((tmp_path / J.MANIFEST).read_text())
    assert m["cases"][0] == {"name": "orig", "solve": True, "flow": [1.0, 0.0, 0.0], "length_m": 0.05, "body": "body",
                             "re": 1e5}
    assert m["cases"][1] == {"name": "pkg", "solve": False}
    with pytest.raises(FileNotFoundError):
        J.pack(tmp_path, [{"name": "missing"}])


def test_each_case_is_meshed_by_the_products_runner_solved_when_asked_and_sent_back_as_numbers(tmp_path, fakes):
    _case(tmp_path, "orig", flow=True)
    _case(tmp_path, "pkg")
    J.pack(tmp_path, [{"name": "orig", "solve": True, "flow": (1, 0, 0), "length_m": 0.05}, {"name": "pkg"}])
    r = J.run_cfd_check(tmp_path, timeout=3600, bashrc="/bashrc")
    assert r["rc"] == 0 and fakes["meshed"] == ["orig", "pkg"]
    orig, pkg = r["cases"]["orig"], r["cases"]["pkg"]
    assert orig["ok"] and orig["cells"] == 1000 and orig["flow"]["drag"] == pytest.approx(0.02)
    assert pkg["ok"] and "flow" not in pkg
    assert fakes["commands"] == list(F.solve_commands(F.TestFlow(flow=(1, 0, 0), length_m=0.05)))
    for name in ("orig", "pkg"):
        cd = tmp_path / J.CASES / name
        assert not (cd / "constant" / "polyMesh").exists() and (cd / "log.snappyHexMesh").exists()   # numbers home
        assert not (cd / "VTK").exists(), "the volume export, up to 114 MB a case, was sent back for nobody"
    assert not (tmp_path / J.CASES / "orig" / "230").exists()


def _pair(ws: Path) -> None:
    for name in ("relax1", "orig"):
        _case(ws, name, flow=True)
    J.pack(ws, [{"name": n, "solve": True, "flow": (1, 0, 0), "length_m": 0.05} for n in ("relax1", "orig")],
           reference={"name": "orig", "budget": 0.005})


def _flows(monkeypatch, drag_spread: float) -> list:
    """Every solve's flow, its drag still moving by `drag_spread`; what was solved, in order."""
    solved: list = []

    def solve(cd, tf, *, bashrc, until, nproc=1):
        assert f"nu {tf.nu:.9g};" in (cd / "constant" / "transportProperties").read_text()
        solved.append(cd.name)
        spread = {"drag": drag_spread, "lift": 0.0, "side": 0.0}
        return {"ok": True, "converged": not drag_spread, "drag": 0.02, "lift": 0.0, "side": 0.0, "spread": spread}
    monkeypatch.setattr(J, "_solve", solve)
    return solved


def test_the_reference_is_solved_first_and_a_settled_one_once(tmp_path, fakes, monkeypatch):
    _pair(tmp_path)
    fakes["cells"] = {"relax1": 700}
    solved = _flows(monkeypatch, 0.0)
    r = J.run_cfd_check(tmp_path, timeout=3600, bashrc="/bashrc")
    assert solved == ["orig", "relax1"]
    assert r["cases"]["orig"]["flow"]["settled"] and r["cases"]["relax1"]["flow"]["re"] == 500.0


@pytest.mark.parametrize("cells", [1000, 1160])
def test_a_case_that_saves_no_cells_over_the_reference_is_not_solved(tmp_path, fakes, monkeypatch, cells):
    # ctc04's package, live: 16% more cells than the original, and its flow solved all the same
    _pair(tmp_path)
    fakes["cells"] = {"relax1": cells}
    solved = _flows(monkeypatch, 0.0)
    r = J.run_cfd_check(tmp_path, timeout=3600, bashrc="/bashrc")
    assert solved == ["orig"] and fakes["meshed"] == ["orig", "relax1"]
    row = r["cases"]["relax1"]
    assert not row["ok"] and row["cells"] == cells and row["why"] == "not solved: it saves no cells"


def test_candidates_of_a_reference_that_never_settles_are_meshed_for_their_cells_and_not_solved(tmp_path, fakes,
                                                                                                  monkeypatch):
    _pair(tmp_path)
    fakes["cells"] = {"relax1": 700}
    solved = _flows(monkeypatch, 0.002)
    r = J.run_cfd_check(tmp_path, timeout=3600, bashrc="/bashrc")
    assert solved == ["orig"] and fakes["meshed"] == ["orig", "relax1"]
    orig, relaxed = r["cases"]["orig"], r["cases"]["relax1"]
    assert orig["ok"] and not orig["flow"]["settled"] and orig["flow"]["re"] == 500.0
    assert not relaxed["ok"] and relaxed["cells"] == 700 and relaxed["why"].endswith("did not settle")


def test_a_case_the_guard_refuses_is_never_meshed(tmp_path, fakes):
    cd = _case(tmp_path, "orig")
    (cd / "system" / "controlDict").write_text("application snappyHexMesh;\nlibs (evil);\n")
    J.pack(tmp_path, [{"name": "orig"}])
    r = J.run_cfd_check(tmp_path, timeout=3600, bashrc="/bashrc")
    assert not r["cases"]["orig"]["ok"] and r["cases"]["orig"]["why"].startswith("refused by the case guard")
    assert fakes["meshed"] == []


def test_a_case_that_did_not_mesh_is_not_solved_and_the_rest_go_on(tmp_path, fakes):
    _case(tmp_path, "orig", flow=True)
    _case(tmp_path, "pkg", flow=True)
    fakes["cells"] = {"orig": 0}
    J.pack(tmp_path, [{"name": "orig", "solve": True, "flow": (1, 0, 0), "length_m": 0.05},
                      {"name": "pkg", "solve": True, "flow": (1, 0, 0), "length_m": 0.05}])
    r = J.run_cfd_check(tmp_path, timeout=3600, bashrc="/bashrc")
    assert r["cases"]["orig"]["why"] == "the case did not mesh" and r["cases"]["pkg"]["ok"]


def test_no_case_starts_on_too_little_of_the_shared_wall(tmp_path, fakes):
    _case(tmp_path, "orig")
    J.pack(tmp_path, [{"name": "orig"}])
    r = J.run_cfd_check(tmp_path, timeout=int(J.MIN_START_S) - 1, bashrc="/bashrc")
    assert r["timed_out"] and r["cases"]["orig"]["why"] == "out of time before it was meshed"
    assert fakes["meshed"] == []


def test_a_workspace_without_a_manifest_is_refused_whole(tmp_path):
    r = J.run_cfd_check(tmp_path, timeout=3600, bashrc="/bashrc")
    assert r["rc"] == 1 and "manifest" in r["log_tail"]


def test_the_mesh_runner_sends_the_cfd_check_engine_to_the_check(tmp_path, monkeypatch):
    from meshpipeline.adapters.mesh_execution import gcs_exchange as gx
    from meshpipeline.contracts.cfd_check_remote import CFD_CHECK_ENGINE
    from meshpipeline.runtime import mesh_runner as mr
    uploaded: list = []
    monkeypatch.setattr(gx, "download_workspace", lambda uri: str(tmp_path))
    monkeypatch.setattr(gx, "upload_result", lambda uri, ws, result: uploaded.append(result))
    monkeypatch.setattr(mr, "_beacon", lambda *a, **k: None)
    monkeypatch.setattr(J, "run_cfd_check", lambda ws, *, timeout: {"rc": 0, "cases": {"orig": {"ok": True}}})
    monkeypatch.setattr("meshpipeline.engines.dispatch.run_engine_local",
                        lambda *a, **k: pytest.fail("a CFD check is not a mesh of the run"))
    out = mr.run("gs://b/jobs/x/input.tar.gz", "gs://b/jobs/x/output.tar.gz", CFD_CHECK_ENGINE, 3600)
    assert out["cases"] == {"orig": {"ok": True}} and uploaded and uploaded[0]["cases"]


def _placed(ws: Path, names=("orig", "relax1", "relax2"), *, most: int = 3) -> None:
    """The cases and their further placements, as the caller renders them: whole cases, one file of each its own."""
    for name in names:
        cd = _case(ws, name, flow=True)
        (cd / "input.stl").write_text("the surface")
        (cd / "system" / "blockMeshDict").write_text("placement 0")
        for n in range(1, most):
            import shutil
            again = ws / J.PLACEMENTS / str(n) / name
            shutil.copytree(cd, again)
            (again / "system" / "blockMeshDict").write_text(f"placement {n}")
    J.pack(ws, [{"name": n, "solve": True, "flow": (1, 0, 0), "length_m": 0.05} for n in names],
           reference={"name": names[0], "budget": 0.005, "noise": 0.0013})


def _drags(monkeypatch, drags: dict) -> list:
    """Every solve's drag by case, one per placement; what was solved, on which placement, in order."""
    solved: list = []

    def solve(cd, tf, *, bashrc, until, nproc=1):
        assert (cd / "input.stl").read_text() == "the surface", "a thinned placement was not made whole"
        n = int((cd / "system" / "blockMeshDict").read_text().split()[-1])
        solved.append((cd.name, n))
        drag = drags[cd.name][n]
        return {"ok": drag is not None, "converged": True, "drag": drag, "lift": 0.0, "side": 0.0,
                "spread": {"drag": 0.0, "lift": 0.0, "side": 0.0}}
    monkeypatch.setattr(J, "_solve", solve)
    return solved


def test_a_further_placement_travels_as_the_files_that_differ(tmp_path):
    _placed(tmp_path)
    sent = sorted(str(f.relative_to(tmp_path / J.PLACEMENTS)) for f in (tmp_path / J.PLACEMENTS).rglob("*") if f.is_file())
    assert sent == sorted(f"{n}/{c}/system/blockMeshDict" for n in (1, 2) for c in ("orig", "relax1", "relax2"))
    assert json.loads((tmp_path / J.MANIFEST).read_text())["reference"]["placements"] == 3


def test_only_a_candidate_one_mesh_cannot_decide_is_measured_again_beside_the_original_until_it_can(
        tmp_path, fakes, monkeypatch):
    _placed(tmp_path)
    fakes["cells"] = {"relax1": 700, "relax2": 500}
    # relax1 reads +0.6%, then +0.1% twice: kept on its mean. relax2 reads +2%: refused at once
    solved = _drags(monkeypatch, {"orig": [1.0, 1.1, 1.2], "relax1": [1.006, 1.1011, 1.2012], "relax2": [1.02, 0, 0]})
    r = J.run_cfd_check(tmp_path, timeout=3600, bashrc="/bashrc")
    assert solved == [("orig", 0), ("relax1", 0), ("relax2", 0), ("orig", 1), ("relax1", 1), ("orig", 2), ("relax1", 2)]
    assert [p["flow"]["drag"] for p in r["cases"]["relax1"]["placements"]] == [1.1011, 1.2012]
    assert "placements" not in r["cases"]["relax2"] and not (tmp_path / J.PLACEMENTS).exists()


def test_a_check_that_refuses_every_candidate_at_once_is_one_placement_long(tmp_path, fakes, monkeypatch):
    _placed(tmp_path)
    fakes["cells"] = {"relax1": 700, "relax2": 1000}                          # relax2 saves nothing: never solved
    solved = _drags(monkeypatch, {"orig": [1.0], "relax1": [1.02]})
    J.run_cfd_check(tmp_path, timeout=3600, bashrc="/bashrc")
    assert solved == [("orig", 0), ("relax1", 0)]


def test_a_placement_the_original_did_not_solve_on_measures_nobody_and_the_next_is_tried(tmp_path, fakes, monkeypatch):
    _placed(tmp_path, ("orig", "relax1"))
    fakes["cells"] = {"relax1": 700}
    solved = _drags(monkeypatch, {"orig": [1.0, None, 1.0], "relax1": [1.004, 1.0, 1.001]})
    r = J.run_cfd_check(tmp_path, timeout=3600, bashrc="/bashrc")
    assert solved == [("orig", 0), ("relax1", 0), ("orig", 1), ("orig", 2), ("relax1", 2)]
    first, second = r["cases"]["relax1"]["placements"]
    assert "flow" not in first and second["flow"]["drag"] == 1.001            # in step with the original's own


def test_no_placement_is_started_on_too_little_of_the_shared_wall(tmp_path, fakes, monkeypatch):
    _placed(tmp_path, ("orig", "relax1"))
    fakes["cells"] = {"relax1": 700}
    solved = _drags(monkeypatch, {"orig": [1.0, 1.0, 1.0], "relax1": [1.004, 1.004, 1.004]})
    clock = {"t": 0.0}
    monkeypatch.setattr(J.time, "monotonic", lambda: clock["t"])
    slow = J._solve

    def solve(cd, tf, **k):
        clock["t"] += 500.0
        return slow(cd, tf, **k)
    monkeypatch.setattr(J, "_solve", solve)
    r = J.run_cfd_check(tmp_path, timeout=1030, bashrc="/bashrc")
    assert solved == [("orig", 0), ("relax1", 0)] and "placements" not in r["cases"]["relax1"]


def test_a_level_further_is_neither_meshed_nor_solved_once_the_one_before_it_is_refused(tmp_path, fakes, monkeypatch):
    for name in ("orig", "relax1", "relax2"):
        _case(tmp_path, name, flow=True)
    row = {"solve": True, "flow": (1, 0, 0), "length_m": 0.05}
    J.pack(tmp_path, [{"name": "orig", **row}, {"name": "relax1", **row}, {"name": "relax2", **row, "after": "relax1"}],
           reference={"name": "orig", "budget": 0.005})
    fakes["cells"] = {"relax1": 700, "relax2": 500}
    drag = {"orig": 0.02, "relax1": 0.0208, "relax2": 0.02}                  # +4%, and then 0% by luck
    monkeypatch.setattr(J, "_solve", lambda cd, tf, **k: {
        "ok": True, "converged": True, "drag": drag[cd.name], "lift": 0.0, "side": 0.0,
        "spread": {"drag": 0.0, "lift": 0.0, "side": 0.0}})
    r = J.run_cfd_check(tmp_path, timeout=3600, bashrc="/bashrc")
    assert fakes["meshed"] == ["orig", "relax1"]
    assert r["cases"]["relax2"]["why"] == "not tried: relax1, which it goes further than, is refused"
