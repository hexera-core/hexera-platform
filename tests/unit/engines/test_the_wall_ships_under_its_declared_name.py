# Responsibility: the wall the customer downloads carries the name they declared.
# Boundaries: reads the DELIVERED artifact, never the declaration it came from.
"""vmtk renamed the declared wall only in its review surface.

A job declaring `lumen_wall` had its report say `lumen_wall` and shipped a polyMesh whose patch was
called `wall`, because `export_openfoam_case` hardcoded the engine's own keyword into the
`$PhysicalNames` block that `gmshToFoam` turns into patch names. The engine's own tag is NOT the
subject here: CellEntityId 1 stays "wall" everywhere inside, which is what `gates.py:129` and
`review_targets._WALL_PATCHES` match on, and renaming that would break vmtk's own boundary gate.

These tests are deliberately NOT circular. vmtk's patch-contract gate compares the manifest's
`patch_types` against the declaration they were copied from, which is why it could never see this.
Every assertion below reads the bytes that ship.
"""
from __future__ import annotations

import subprocess as sp

import numpy as np
import pytest
import pyvista as pv
import vtk


def _workspace(tmp_path, *, declared: list[tuple[str, str]] | None) -> None:
    """A finished one-tet fill: entity 1 is the wall, entity 2 a cap. `declared` writes the
    workspace's patch contract in the form workspace_facts.contract_patches parses."""
    pts = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=float)
    faces = [(0, 2, 1), (0, 1, 3), (1, 2, 3), (0, 3, 2)]
    cells = np.hstack([[4, 0, 1, 2, 3]] + [[3, *f] for f in faces]).astype(np.int64)
    ctypes = np.array([vtk.VTK_TETRA] + [vtk.VTK_TRIANGLE] * 4, dtype=np.uint8)
    g = pv.UnstructuredGrid(cells, ctypes, pts)
    g.cell_data["CellEntityIds"] = np.array([0, 1, 1, 1, 2], dtype=np.int32)
    g.save(str(tmp_path / "mesh.vtu"))
    if declared is not None:
        (tmp_path / "patches_contract.txt").write_text(
            "\n".join(f"  • {n}  →  type {t}" for n, t in declared), encoding="utf-8")


def _fake_gmshtofoam(argv, **kw):
    import pathlib
    pm = pathlib.Path(kw["cwd"]) / "constant" / "polyMesh"
    pm.mkdir(parents=True, exist_ok=True)
    for n in ("points", "faces", "owner", "neighbour", "boundary"):
        (pm / n).write_text(n)
    return sp.CompletedProcess(argv, 0, stdout="", stderr="")


def _physical_names(tmp_path) -> list[str]:
    """The names in the shipped volume file, which become the polyMesh patch names."""
    text = (tmp_path / "mesh_volume.msh").read_text()
    block = text.split("$PhysicalNames", 1)[1].split("$EndPhysicalNames", 1)[0]
    return [ln.split('"')[1] for ln in block.splitlines() if '"' in ln]


@pytest.mark.parametrize("declared", ["lumen_wall", "artery_wall"])
def test_the_shipped_wall_carries_the_declared_name(tmp_path, monkeypatch, declared):
    from meshpipeline.engines.vmtk import vmtk_runner as R
    _workspace(tmp_path, declared=[(declared, "wall"), ("inlet", "inlet")])
    monkeypatch.setattr(R, "run_guarded", _fake_gmshtofoam)

    assert R.export_openfoam_case(tmp_path, timeout=300) == "openfoam_case"

    names = _physical_names(tmp_path)
    assert declared in names, (
        f"the delivered volume names {names}; the customer's polyMesh must carry {declared!r}, "
        "the name the manifest and the review surface already report")
    assert "wall" not in names, (
        f"the engine keyword still ships alongside the declared name: {names}")


def test_an_undeclared_wall_keeps_the_engine_keyword(tmp_path, monkeypatch):
    """No contract in the workspace must not invent a name."""
    from meshpipeline.engines.vmtk import vmtk_runner as R
    _workspace(tmp_path, declared=None)
    monkeypatch.setattr(R, "run_guarded", _fake_gmshtofoam)

    assert R.export_openfoam_case(tmp_path, timeout=300) == "openfoam_case"
    assert "wall" in _physical_names(tmp_path)


def test_a_contract_with_no_wall_keeps_the_engine_keyword(tmp_path, monkeypatch):
    """A declaration that names no wall is not a name to ship."""
    from meshpipeline.engines.vmtk import vmtk_runner as R
    _workspace(tmp_path, declared=[("inlet", "inlet"), ("outlet", "outlet")])
    monkeypatch.setattr(R, "run_guarded", _fake_gmshtofoam)

    assert R.export_openfoam_case(tmp_path, timeout=300) == "openfoam_case"
    assert "wall" in _physical_names(tmp_path)


def test_the_name_comes_from_the_one_reader_the_rest_of_the_engine_uses(tmp_path):
    """Not a second derivation of the same name: this is the accessor snappy already calls."""
    from meshpipeline.engines.workspace_facts import contract_wall_patch
    _workspace(tmp_path, declared=[("lumen_wall", "wall"), ("inlet", "inlet")])
    assert contract_wall_patch(tmp_path) == "lumen_wall"
    assert contract_wall_patch(tmp_path / "nonexistent") is None
