# Responsibility: Prove on the REAL kernel and the REAL gmsh members that the injected `sliver_face` case (a step
#                 1e-5..2e-5 x the diagonal deep cut into a large planar face - every gmsh member fails it) is FIXED
#                 by the shared sliver ladder's rule seed, sized from the low_quality detector's own measurement.
# Boundaries: the native tier. The ladder's rows and parameters are unit-tested (tests/unit/cad/repair_v5/
#             test_sliver_ladder.py); here the measurement, the op and the meshers are real.
from __future__ import annotations

import importlib.util
import random
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("gmsh", reason="gmsh is a native-tier dependency")
pytest.importorskip("OCP.BRepAlgoAPI", reason="the CAD kernel is a native-tier dependency")

from meshpipeline.cad.repair_v4.ops import quality as Q  # noqa: E402
from meshpipeline.cad.repair_v4.ops.shells import _entities  # noqa: E402
from meshpipeline.cad.repair_v4.verdict.gmsh_members import GmshAlt, GmshDefault, GmshProd  # noqa: E402
from meshpipeline.cad.repair_v4.verdict.panel import run_panel  # noqa: E402
from meshpipeline.cad.repair_v4.worker_pool import WorkerPool  # noqa: E402
from meshpipeline.cad.repair_v5 import quality as QL  # noqa: E402
from meshpipeline.cad.repair_v5.quality_kernel import quality_facts  # noqa: E402

TIMEOUT_S = 600


def _inject_module() -> Any:
    path = Path("/srv/devtools/validation/v4_eval/inject.py")
    if not path.exists():
        path = Path(__file__).resolve().parents[2] / "devtools" / "validation" / "v4_eval" / "inject.py"
    spec = importlib.util.spec_from_file_location("v4_eval_inject_sliver", path)
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[spec.name] = module  # type: ignore[union-attr]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@pytest.fixture(scope="module")
def pool() -> Iterator[WorkerPool]:
    p = WorkerPool(1, start_timeout_s=180)
    try:
        yield p
    finally:
        p.close()


def _step(shape: Any, path: Path) -> str:
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    writer = STEPControl_Writer()
    writer.Transfer(shape, STEPControl_AsIs)
    assert writer.Write(str(path)) == IFSelect_RetDone
    return str(path)


def _brep(shape: Any, path: Path) -> str:
    from OCP.BRepTools import BRepTools

    assert BRepTools.Write_s(shape, str(path))
    return str(path)


def _injected() -> tuple[Any, dict]:
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox

    inj = _inject_module()
    return inj._sliver_face(BRepPrimAPI_MakeBox(200.0, 150.0, 60.0).Shape(), random.Random("sliver_face:1"), None)


def _diag(shape: Any) -> float:
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box)
    x0, y0, z0, x1, y1, z1 = box.Get()
    return float(((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2) ** 0.5)


def test_the_injected_sliver_face_is_fixed_by_the_ladders_rule_seed(pool: WorkerPool, tmp_path: Path) -> None:
    from meshpipeline.cad.repair_v4.ws_kernel import read_brep

    shape, label = _injected()
    members = [GmshProd(), GmshDefault(), GmshAlt()]
    before = run_panel(pool, _step(shape, tmp_path / "in.step"), members, timeout_s=TIMEOUT_S)
    assert all(r.status != "pass" for r in before), [(r.name, r.status, r.error_kind) for r in before]

    # the low_quality detector at the shipped element size (h = diag / 10, e = h / 10) finds the step's wall
    h = _diag(shape) / 10.0
    facts = quality_facts(shape, e_mm=QL.e_of(h))
    reverse = {("F", i): f"F{i}" for i in range(1, len(_entities(shape, "face")) + 1)}
    reverse.update({("E", i): f"E{i}" for i in range(1, len(_entities(shape, "edge")) + 1)})
    faults = [f for f in QL.faults_of(facts, reverse, h_mm=h) if f.kind in ("sliver", "small_face")]
    assert faults, facts
    params = faults[0].params
    payload = {"brep_path": _brep(shape, tmp_path / "in.brep"), "out_path": str(tmp_path / "out.brep"),
               "quantum": 1e-6, "part_diag_mm": _diag(shape),
               "params": {"max_dev_mm": params["max_dev_mm"], "feature_deg": params["feature_deg"]},
               "targets": [{"id": f.entity, "type": "face", "index": int(f.entity[1:])} for f in faults[:QL.MAX_AIM]],
               "ids": {}}
    answer = Q._merge_sliver(payload)
    assert "declined" not in answer, answer
    out = read_brep(payload["out_path"])
    assert Q._valid(out)
    assert answer["params"]["measured"]["old_to_new"] <= label["depth_mm"] * 1.01 + 1e-9

    after = run_panel(pool, _step(out, tmp_path / "out.step"), members, timeout_s=TIMEOUT_S)
    assert all(r.status == "pass" for r in after), [(r.name, r.status, r.error_kind) for r in after]
