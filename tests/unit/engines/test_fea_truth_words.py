# Responsibility: Verify that an FEA result says what was measured: parts that touch nowhere are "not joined" everywhere they are described (plan, result, reviewer, stage), the flow route's cell limit is not an FEA mesh's note, and a big surface is thinned for the view.
"""PLAN-fea-17 (parts apart), LAD-cfd-4 (not on an FEA mesh), RUN-7 (the view cap)."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np

from meshpipeline.engines import fea_plan as P

_APART = {"mode": "bonded", "pairs": 0, "interfaces": 0, "connection": "bonded",
          "parts": [{"id": "Part_1"}, {"id": "Part_2"}, {"id": "Part_3"}],
          "notes": ["Part_1, Part_2 and Part_3 touch no other part: in the mesh each is a separate piece, held only by "
                    "the supports you set in your solver."]}


def test_parts_that_touch_nowhere_are_said_not_joined_in_the_plan():
    words = P.assembly_words(_APART)
    said = " ".join(words)
    assert "Not joined" in said and "3 parts do not touch" in said
    assert "Bonded" not in said and "share their nodes" not in said
    # a pair that touches keeps the bonded words
    touching = {**_APART, "pairs": 2, "interfaces": 2}
    assert P.apart_words(touching) == "" and any("Bonded" in w for w in P.assembly_words(touching))
    assert P.apart_words({"parts": [{"id": "Part_1"}], "pairs": 0}) == ""


def test_the_result_block_says_not_joined():
    from meshpipeline.engines.fea_results import assembly_block
    got = assembly_block({**_APART, "joints": [], "pairs": [], "absorbed": []})
    assert got["words"].startswith("Not joined")


def test_the_reviewer_is_told_the_parts_are_apart():
    from meshpipeline.engines import fea_review as R
    check = R.assembly_checklist({"mode": "bonded", "parts": [{"elements": 5}, {"elements": 5}, {"elements": 5}],
                                  "joints": []}, {"assembly": _APART, "faces": []}, 30)
    assert check["apart"] is True
    touching = R.assembly_checklist({"mode": "bonded", "parts": [{"elements": 5}, {"elements": 5}], "joints": []},
                                    {"assembly": {**_APART, "pairs": 1, "interfaces": 1}, "faces": []}, 20)
    assert touching["apart"] is False


def test_the_stage_says_not_joined_when_it_measured_no_touch():
    from meshpipeline.application.geometry_confirmation import FEA_APART_WORDS, fea_confirmation_message
    body = SimpleNamespace(part="Blades", bodies=3, parts_summary="3 parts: Part_1, Part_2 and Part_3",
                           fea_connection="bonded", joints_summary="", gap_summary="", pairs_summary="",
                           plan_summary="", mesh_as_summary="", parts_apart=True)
    msg = fea_confirmation_message(body)
    assert FEA_APART_WORDS in msg and "Parts connected: bonded" not in msg


def test_an_fea_mesh_gets_no_flow_cell_limit_note():
    from meshpipeline.engines.resolution_policy import gate_cell_limit
    ctx = SimpleNamespace(manifest_or_load=lambda: {"cell_count": 14_070_761, "engine": "gmsh",
                                                    "quality": {"fea": {"plan": {"base_size_m": 0.19}}}},
                          engine="gmsh", workspace=None)
    assert gate_cell_limit(ctx) == (True, "")


def test_a_big_surface_is_thinned_for_the_view(monkeypatch):
    from meshpipeline.engines.gmsh import viewer_surface as VS
    n = 40
    g = np.stack(np.meshgrid(np.arange(n), np.arange(n), indexing="ij"), -1).reshape(-1, 2).astype(float)
    pts = np.c_[g, np.zeros(len(g))]
    tris = [[i * n + j, (i + 1) * n + j, i * n + j + 1] for i in range(n - 1) for j in range(n - 1)]
    tris += [[(i + 1) * n + j, (i + 1) * n + j + 1, i * n + j + 1] for i in range(n - 1) for j in range(n - 1)]
    mesh = {"points": pts, "cells": [], "patches": [("Face_1", tris)]}
    monkeypatch.setattr(VS, "VIEW_MAX_TRIANGLES", 10_000)
    assert VS.thinned_for_view(mesh) is mesh
    monkeypatch.setattr(VS, "VIEW_MAX_TRIANGLES", 500)
    thin = VS.thinned_for_view(mesh)
    assert thin is not mesh and len(thin["patches"][0][1]) < len(tris)


def test_an_exporter_file_label_is_no_part_name():
    from meshpipeline.cad.fea_assembly import readable_body_name
    assert [readable_body_name(n) for n in ('Document', 'Document_1', 'Untitled 2', 'Blade A')] == ['', '', '', 'Blade A']


def test_the_mesh_check_counts_elements_through_a_root():
    from meshpipeline.engines import fea_checks as C
    # two faces meeting along x (y=0): face 1 in the xy plane, face 2 in the xz plane, rows of 1 mm triangles
    pts, ids, f1, f2 = [], [], [], []
    for i in range(6):
        for j, (y, z) in enumerate([(0.0, 0.0), (0.001, 0.0), (0.0, 0.001)]):
            pts.append([i * 0.001, y, z])
            ids.append(i * 3 + j + 1)
    for i in range(5):
        a, b = i * 3 + 1, (i + 1) * 3 + 1
        f1 += [[a, b, a + 1], [b, b + 1, a + 1]]
        f2 += [[a, b, a + 2], [b, b + 2, a + 2]]
    mesh = SimpleNamespace(node_ids=np.asarray(ids), xyz=np.asarray(pts), faces={1: np.asarray(f1), 2: np.asarray(f2)})
    h = C.junction_size(mesh, [1], [2])
    assert 0.001 <= h <= 0.0015                     # the 1 mm row along the shared edge (and its diagonals)
    assert C.junction_size(mesh, [1], [7]) is None
    plan = {"base_size_m": 0.05, "zones": [{"id": "J1", "kind": "junction", "faces": ["Face_1", "Face_2"],
                                            "size_m": 0.001, "thickness_m": 0.0045, "wall_elements": 3}]}
    got = C.measure(mesh, plan)["junctions"]
    assert got["places"] == 1 and got["min"] >= 3 and got["short"] == []
    thin = {**plan, "zones": [{**plan["zones"][0], "thickness_m": 0.002}]}
    out = C.measure(mesh, thin)
    assert out["junctions"]["short"][0]["zone"] == "J1"
    assert "J1" not in out["short"]                 # reported, never a zone the ladder re-meshes
    # PLAN-fea-40: the section the root runs into, through its own wall, by the size on its face - reported too
    sec = {**plan, "zones": plan["zones"] + [{"id": "S1", "kind": "section", "faces": ["Face_1", "Face_2"],
                                              "size_m": 0.002, "thickness_m": 0.012, "wall_elements": 6}]}
    got = C.measure(mesh, sec)
    assert got["sections"]["places"] == 1 and got["sections"]["min"] >= 6 and "S1" not in got["short"]


def test_the_result_says_the_roots_and_necks_in_plain_words():
    from meshpipeline.engines.fea_results import roots_block
    got = roots_block({"junctions": {"min": 2.84, "needed": 3, "places": 15, "short": []},
                       "sections": {"min": 6.12, "needed": 6, "places": 15, "short": []}})
    assert got["words"] == ("Roots and necks (15 place(s)): at least 2.8 elements through the thin wall where it meets "
                            "the thicker part (3 planned); at least 6.1 elements through the section it runs into "
                            "(6 planned).")
    assert roots_block({"junctions": {"places": 0}}) is None
