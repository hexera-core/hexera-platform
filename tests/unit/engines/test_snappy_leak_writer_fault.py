# Responsibility: Verify RUN-14: snappyHexMesh stopped in its leak-path writer ("wall not found in table", job 531a257b) is told as its own failure, not "a setup issue", and the pass is meshed once more without the sealed-space points - the run that cannot reach the writer - in parallel and in serial; any other failure is left as it is.
# Boundaries: parallel_stages' reading on the site's and the lab's own log lines; the native runner with a stand-in OpenFOAM whose mesher stops exactly that way while its dict carries locationsOutsideMesh. No OpenFOAM.
from __future__ import annotations

from pathlib import Path

import pytest

from meshpipeline.engines.snappy import native as N
from meshpipeline.engines.snappy import parallel_stages as ps

#: the dict line render_snappy_case writes for a sealed space (engines/sealed_cavities)
DICT = ("castellatedMeshControls { maxLocalCells 100; refinementSurfaces { wall { level (5 5); } }\n"
        "  locationInMesh (-4.68 -4.464 -3.8948); allowFreeStandingZoneFaces true;\n"
        "  locationsOutsideMesh ((0.8 0 0)); useLeakClosure true; }\nsnapControls { nSmoothPatch 3; }\n")
#: the lab reproduction (testlab-4, OpenFOAM v2412, a body patch named wall, 16 ranks and serial)
PARALLEL_LOG = ("    Removed group 'wall' which clashes with patch 1 of the same name.\n"
                "[1] --> FOAM FATAL ERROR: (openfoam-2412 patch=260127)\n"
                "[1] wall not found in table.  Valid entries: 1(processor)\n")
SERIAL_LOG = ("--> FOAM FATAL ERROR: (openfoam-2412 patch=260127)\n"
              "wall not found in table.  Valid entries: 0()\n")


def test_the_leak_writer_fault_is_read_from_the_log_and_the_dict():
    for log in (PARALLEL_LOG, SERIAL_LOG, "FOAM FATAL ERROR: wall not found in table. Valid entries: 1(processor)"):
        words = ps.leak_writer_fault(log, DICT)
        assert words and "'wall'" in words and "leak" in words
    # not without sealed-space points (no leak-path writer runs then), and not any other fatal error
    assert ps.leak_writer_fault(PARALLEL_LOG, ps.without_outside_points(DICT)) is None
    assert ps.leak_writer_fault("--> FOAM FATAL ERROR: cannot find file \"wall.stl\"", DICT) is None
    assert ps.leak_writer_fault("", DICT) is None


def test_the_recovery_dict_drops_only_the_sealed_space_points():
    out = ps.without_outside_points(DICT)
    assert "locationsOutsideMesh" not in out and "useLeakClosure" not in out
    assert out == DICT.replace("\n  locationsOutsideMesh ((0.8 0 0)); useLeakClosure true;", "")
    assert "allowFreeStandingZoneFaces true; }" in out and out.count("{") == out.count("}")
    many = "locationsOutsideMesh ((0 0 0) (1 1 1)); useLeakClosure true; x 1;"
    assert ps.without_outside_points(many).strip() == "x 1;"


#: a stand-in OpenFOAM whose mesher stops in the leak-path writer while its dict names sealed-space points
FAKE_BASHRC = r"""
_poly() { mkdir -p constant/polyMesh; for f in points faces owner neighbour boundary; do echo x > constant/polyMesh/$f; done; }
_mesh() {
  if [ -n "${FAKE_ALWAYS_FAIL:-}" ] || grep -q locationsOutsideMesh system/snappyHexMeshDict; then
    echo "Removing mesh beyond surface intersections"
    if [ -n "${FAKE_OTHER_FAIL:-}" ]; then echo "--> FOAM FATAL ERROR: cannot open file"; return 1; fi
    echo "[1] --> FOAM FATAL ERROR: (openfoam-2412 patch=260127)"
    echo "[1] wall not found in table.  Valid entries: 1(processor)"
    return 1
  fi
  _poly; echo "Finished meshing without any errors"; return 0
}
blockMesh() { _poly; echo "End"; }
surfaceFeatureExtract() { echo "End"; }
decomposePar() { mkdir -p processor0; echo "End"; }
reconstructParMesh() { _poly; echo "End"; }
mpirun() { _mesh; }
snappyHexMesh() { _mesh; }
"""


def _case(tmp_path: Path) -> tuple[Path, Path]:
    ws = tmp_path / "ws"
    (ws / "system").mkdir(parents=True)
    (ws / "constant" / "triSurface").mkdir(parents=True)
    (ws / "system" / "snappyHexMeshDict").write_text(DICT)
    rc = tmp_path / "fake_bashrc"
    rc.write_text(FAKE_BASHRC)
    return ws, rc


@pytest.fixture
def quiet_native(monkeypatch):
    monkeypatch.setattr(N, "_measure", lambda *_a, **_k: None)
    monkeypatch.setattr(N, "_export_volume_timed", lambda *_a, **_k: 0.0)


@pytest.mark.parametrize("ranks", [4, 1])
def test_a_pass_stopped_in_the_leak_writer_is_meshed_once_more_without_the_points(tmp_path, monkeypatch,
                                                                                 quiet_native, ranks):
    # fewer ranks or serial is no way out: the lab's serial run stopped the same way ("Valid entries: 0()")
    monkeypatch.setattr(N, "_rank_count", lambda **_k: ranks)
    ws, rc = _case(tmp_path)
    out = N._run_snappy_local(ws, bashrc=str(rc), timeout=120)
    assert out["rc"] == 0, out
    fault = out["leak_writer_fault"]
    assert fault["recovered"] is True and fault["rule"] == ps.LEAK_WRITER_RULE == "RUN-14"
    assert "locationsOutsideMesh" not in (ws / "system" / "snappyHexMeshDict").read_text()
    assert "not found in table" in (ws / N.LEAK_WRITER_LOG).read_text()
    assert "Finished meshing" in (ws / "snappyHexMesh.log").read_text()


def test_a_recovery_that_fails_too_is_said_as_that_once(tmp_path, monkeypatch, quiet_native):
    from meshpipeline.engines.snappy.judge import _repair_message
    monkeypatch.setattr(N, "_rank_count", lambda **_k: 4)
    monkeypatch.setenv("FAKE_ALWAYS_FAIL", "1")
    ws, rc = _case(tmp_path)
    out = N._run_snappy_local(ws, bashrc=str(rc), timeout=120)
    assert out["rc"] != 0 and out["leak_writer_fault"]["recovered"] is False
    snappy_runs = [s for s in out["stages"] if s["log"] == "snappyHexMesh.log"]
    assert len(snappy_runs) == 1, "made again once, never more"
    words = _repair_message("rc", out, {})
    assert "LEAK-PATH STEP" in words and "setup issue" not in words


def test_any_other_failure_is_left_as_it_is(tmp_path, monkeypatch, quiet_native):
    monkeypatch.setattr(N, "_rank_count", lambda **_k: 4)
    monkeypatch.setenv("FAKE_OTHER_FAIL", "1")
    ws, rc = _case(tmp_path)
    out = N._run_snappy_local(ws, bashrc=str(rc), timeout=120)
    assert out["rc"] != 0 and "leak_writer_fault" not in out
    assert "locationsOutsideMesh" in (ws / "system" / "snappyHexMeshDict").read_text()
    assert not (ws / N.LEAK_WRITER_LOG).exists()


def test_the_user_is_told_in_plain_words(tmp_path):
    import asyncio

    from meshpipeline.engines.snappy import drivers as D

    said: list[str] = []

    class Pub:
        async def awarn(self, text, op_id=""):
            said.append(text)

    asyncio.run(D._tell_leak_writer_fault({"leak_writer_fault": {"recovered": True, "words": "x"}}, Pub(),
                                          attempt=1, job_id="j"))
    asyncio.run(D._tell_leak_writer_fault({"rc": 1}, Pub(), attempt=2, job_id="j"))
    assert said == [D.LEAK_WRITER_WORDS]
    assert "setup" not in said[0] and "closed space inside" in said[0]
