# Responsibility: Pin TIME-29 - a running cfMesh step says how far it is, from the lines the tool really prints.
from __future__ import annotations

from meshpipeline.contracts.narration import plain
from meshpipeline.engines.mesher_stage import read_stage

# the lines cartesianMesh printed on the lab's car with wheels (4 Dec 2026), in order, cut to the step heads
_OCTREE = "Setting root cube size and refinement parameters\nRefining boundary\nRefining boxes inside objects\n"
_CELLS = "Extracting polyMesh\nCreating polyMesh from octree\nMesh has :\n2760939 vertices\n2100549 cells\n"
_SURFACE = "Smoothing mesh surface before mapping.\nMapping vertices onto surface\nNew cells size 2100549\n"
_LAYERS = ("Starting creating layer cells\nFinished creating layer cells\nStarting smoothing the mesh\n"
           "Starting untangling the mesh\nIteration 0. Number of bad faces is 236\nIteration 1. Number of bad faces "
           "is 16\nFinished untangling the mesh\nFinished smoothing the mesh\nStarting refining boundary layers\n"
           "Number of newly generated cells 782694\nFinished refining boundary layers\n"
           "Starting optimising boundary layer\nSmoothing boundary hair vectors\n")


def _log(ws, text, name="cartesianMesh.log"):
    (ws / name).write_text(text)
    return ws


def test_each_cfmesh_step_is_read_from_the_line_it_really_prints(tmp_path):
    assert read_stage(_log(tmp_path, _OCTREE))["key"] == "octree"
    assert read_stage(_log(tmp_path, _OCTREE + _CELLS))["key"] == "cells"
    assert read_stage(_log(tmp_path, _OCTREE + _CELLS + _SURFACE))["key"] == "surface"
    got = read_stage(_log(tmp_path, _OCTREE + _CELLS + _SURFACE + _LAYERS))
    assert got["key"] == "layers" and got["n"] == 2100549
    assert got["words"] == "Building boundary layers: smoothing the layer cells"
    done = read_stage(_log(tmp_path, _OCTREE + _CELLS + _SURFACE + _LAYERS + "Renumbering the mesh\n"))
    assert done["key"] == "balancing"


def test_the_layer_step_says_its_bad_faces_left(tmp_path):
    text = _OCTREE + _CELLS + _SURFACE + _LAYERS + "".join(
        f"Iteration {i}. Number of bad faces is {n}\n" for i, n in enumerate([565, 26, 352]))
    got = read_stage(_log(tmp_path, text))
    assert got["words"] == "Building boundary layers: smoothing the layer cells, 352 bad faces left"
    assert plain(got["words"]) == got["words"]                         # passes the leak guard: no tool name


def test_the_untangling_says_its_bad_faces_left(tmp_path):
    text = _OCTREE + _CELLS + _SURFACE + "Starting smoothing the mesh\nStarting untangling the mesh\n" \
        "Iteration 0. Number of bad faces is 2093\nIteration 1. Number of bad faces is 1240\n"
    got = read_stage(_log(tmp_path, text))
    assert got["key"] == "improving" and got["words"] == "Improving cell quality: 1,240 bad faces left"


def test_the_optimiser_says_its_pass_of_its_passes_and_never_a_region_size_as_a_count(tmp_path):
    text = ("Exec   : improveMeshQuality -nLoops 10 -nIterations 50 -nSurfaceIterations 5\n"
            "Iteration 0. Number of bad faces is 4441\nNew cells size 1200\n1200 cells\n"
            "Iteration 1. Number of bad faces is 3000\nIteration 0. Number of bad faces is 2519\n"
            "Iteration 0. Number of bad faces is 1240\n")
    got = read_stage(_log(tmp_path, text, "improveMeshQuality.log"))
    assert got["key"] == "improving" and "n" not in got
    assert got["words"] == "Improving cell quality, pass 3 of 10: 1,240 bad faces left"
    assert plain(got["words"]) == got["words"]
    first = read_stage(_log(tmp_path, "Exec   : improveMeshQuality -nLoops 10\n", "improveMeshQuality.log"))
    assert first == {"key": "improving", "label": "improving cell quality", "tool": "improveMeshQuality"}
