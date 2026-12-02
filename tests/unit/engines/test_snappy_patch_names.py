# Responsibility: Verify RUN-15: a patch named like an OpenFOAM patch group (a body wall named `wall`) is meshed under a private name and gets its own name back before anything reads the mesh - the dicts, every boundary file and the logs exactly as before - so snappyHexMesh's leak closure runs (no RUN-14 fallback) and the delivered names do not change.
# Boundaries: engines/snappy/patch_names on dict and boundary text; the native runner with a stand-in OpenFOAM that stops in the leak-path step only while a patch is named `wall`. No OpenFOAM.
from __future__ import annotations

from pathlib import Path

import pytest

from meshpipeline.engines.snappy import native as N
from meshpipeline.engines.snappy import patch_names as PN

SHM = (
    "FoamFile{ version 2.0; format ascii; class dictionary; object snappyHexMeshDict; }\n"
    "castellatedMesh true; snap true; addLayers true;\n"
    'geometry { wall.stl { type triSurfaceMesh; name wall; regions { wall { name wall; } } } thin_level2 '
    '{ type triSurfaceMesh; file "refine/thin_level2.stl"; name thin_level2; } }\n'
    'castellatedMeshControls { features ( { file "wall.eMesh"; level 6; } );\n'
    "  refinementSurfaces { wall { level (5 5); regions { wall { level (5 5); patchInfo { type wall; } } } } }\n"
    "  refinementRegions { wall { mode distance; levels ((0.06 5)); } }\n"
    "  locationInMesh (-4 -4 -3); locationsOutsideMesh ((0.8 0 0)); useLeakClosure true; }\n"
    "addLayersControls { layers { wall { nSurfaceLayers 3; } wall_thin { nSurfaceLayers 2; } } }\n")
BMD = ("boundary (farfield { type patch; faces ((0 3 2 1)); } wall { type wall; faces ((0 1 5 4)); } "
       "symmetry { type symmetry; faces ((2 3 7 6)); });\n")
CPD = "patches ( { name wall; patchInfo { type wall; } constructFrom patches; patches (wall wall_thin); } );\n"
BOUNDARY = ("2\n(\n    farfield\n    {\n        type            patch;\n        nFaces          4;\n    }\n"
            "    wall\n    {\n        type            wall;\n        inGroups        1(wall);\n        nFaces 9;\n    }\n)\n")


def _case(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    (ws / "system").mkdir(parents=True)
    (ws / "system" / "snappyHexMeshDict").write_text(SHM)
    (ws / "system" / "blockMeshDict").write_text(BMD)
    (ws / "system" / "createPatchDict").write_text(CPD)
    return ws


def test_only_names_are_hidden_never_a_type_a_group_a_file_or_a_solid(tmp_path):
    ws = _case(tmp_path)
    (ws / ".snapped_mesh" / "processor0" / "constant" / "polyMesh").mkdir(parents=True)
    kept = ws / ".snapped_mesh" / "processor0" / "constant" / "polyMesh" / "boundary"
    kept.write_text(BOUNDARY)
    mapping = PN.hide(ws)
    assert mapping == {"symmetry": "symmetry_hxown", "wall": "wall_hxown"}
    shm = (ws / "system" / "snappyHexMeshDict").read_text()
    assert "wall.stl { type triSurfaceMesh; name wall_hxown; regions { wall { name wall_hxown; } } }" in shm
    assert 'file "wall.eMesh"' in shm and "patchInfo { type wall; }" in shm
    assert "refinementSurfaces { wall_hxown { level (5 5); regions { wall_hxown {" in shm
    assert "refinementRegions { wall_hxown { mode distance" in shm
    assert "layers { wall_hxown { nSurfaceLayers 3; } wall_thin { nSurfaceLayers 2; } }" in shm
    assert "wall_hxown { type wall; faces" in (ws / "system" / "blockMeshDict").read_text()
    assert "symmetry_hxown { type symmetry;" in (ws / "system" / "blockMeshDict").read_text()
    assert ("name wall_hxown; patchInfo { type wall; } constructFrom patches; patches (wall_hxown wall_thin);"
            in (ws / "system" / "createPatchDict").read_text())
    b = kept.read_text()
    assert "    wall_hxown\n    {" in b and "inGroups        1(wall);" in b and "type            wall;" in b
    # the undo is exact, everywhere
    (ws / "snappyHexMesh.log").write_text("Adding patches for surface regions\n1  wall  wall_hxown\n")
    assert PN.show(ws) == mapping
    assert (ws / "system" / "snappyHexMeshDict").read_text() == SHM
    assert (ws / "system" / "blockMeshDict").read_text() == BMD
    assert (ws / "system" / "createPatchDict").read_text() == CPD
    assert kept.read_text() == BOUNDARY
    assert "wall_hxown" not in (ws / "snappyHexMesh.log").read_text()
    assert not (ws / PN.FILE).exists()


def test_a_case_with_no_group_named_patch_is_not_touched(tmp_path):
    ws = tmp_path / "ws"
    (ws / "system").mkdir(parents=True)
    text = SHM.replace("wall", "body").replace("type body", "type wall")
    (ws / "system" / "snappyHexMeshDict").write_text(text)
    assert PN.hide(ws) == {}
    assert (ws / "system" / "snappyHexMeshDict").read_text() == text and not (ws / PN.FILE).exists()
    assert PN.show(ws) == {}


#: the stand-in OpenFOAM: the leak-path step stops while a patch is NAMED wall (OpenFOAM erases the group then)
FAKE_BASHRC = r"""
_poly() { mkdir -p constant/polyMesh; for f in points faces owner neighbour; do echo x > constant/polyMesh/$f; done
  n=$(grep -o "name [A-Za-z_]*;" system/snappyHexMeshDict | head -1 | sed "s/name //; s/;//")
  printf '1\n(\n    %s\n    {\n        type            wall;\n        inGroups        1(wall);\n    }\n)\n' "$n" > constant/polyMesh/boundary; }
_mesh() {
  if grep -q "name wall;" system/snappyHexMeshDict && grep -q locationsOutsideMesh system/snappyHexMeshDict; then
    echo "    Removed group 'wall' which clashes with patch 1 of the same name."
    echo "[1] wall not found in table.  Valid entries: 1(processor)"; return 1
  fi
  _poly; echo "Leak closed: closure faces written"; echo "Finished meshing without any errors"; return 0
}
blockMesh() { mkdir -p constant/polyMesh; echo "End"; }
surfaceFeatureExtract() { echo "End"; }
decomposePar() { mkdir -p processor0; echo "End"; }
reconstructParMesh() { _poly; echo "End"; }
mpirun() { _mesh; }
snappyHexMesh() { _mesh; }
"""


@pytest.mark.parametrize("ranks", [4, 1])
def test_the_leak_is_closed_under_the_private_name_and_the_mesh_keeps_its_names(tmp_path, monkeypatch, ranks):
    monkeypatch.setattr(N, "_rank_count", lambda **_k: ranks)
    monkeypatch.setattr(N, "_measure", lambda *_a, **_k: None)
    monkeypatch.setattr(N, "_export_volume_timed", lambda *_a, **_k: 0.0)
    ws = _case(tmp_path)
    (ws / "system" / "createPatchDict").unlink()
    (ws / "constant" / "triSurface").mkdir(parents=True)
    rc = tmp_path / "fake_bashrc"
    rc.write_text(FAKE_BASHRC)
    out = N._run_snappy_local(ws, bashrc=str(rc), timeout=120)
    assert out["rc"] == 0, out
    assert "leak_writer_fault" not in out, "the leak closure ran: no fallback run without the sealed-space points"
    assert "    wall\n    {" in (ws / "constant" / "polyMesh" / "boundary").read_text()
    assert (ws / "system" / "snappyHexMeshDict").read_text() == SHM, "the case's dict as it was authored"
    assert "wall_hxown" not in (ws / "snappyHexMesh.log").read_text()
