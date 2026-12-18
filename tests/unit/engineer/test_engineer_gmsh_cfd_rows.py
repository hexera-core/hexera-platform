# Responsibility: Pin E2 on the gmsh flow route: every command Opus set gets a row; one the route did not use is said as
# not applied, never left silent.
# Boundaries: the row helper only; no gmsh build runs.
from __future__ import annotations

from meshpipeline.engineer.routes import gmsh_cfd as GC


def test_a_command_the_route_did_not_use_is_said_as_not_applied():
    controls = [{"id": "C1", "op": "size", "where": ["all"], "size_mm": 2.0},
                {"id": "C2", "op": "set_ground"}, {"id": "C3", "op": "quality_limits", "max_non_ortho": 60},
                {"id": "C4", "op": "engine", "name": "gmsh_cfd"}]
    applied = [{"id": "C1", "op": "size", "done": True, "note": "2 mm"}]
    GC.unused_rows(controls, applied)
    rows = {r["id"]: r for r in applied}
    assert set(rows) == {"C1", "C2", "C3"}                     # the engine choice is not a mesh setting
    assert rows["C1"]["done"]
    for cid in ("C2", "C3"):
        assert not rows[cid]["done"] and rows[cid]["note"].startswith("not applied")


def test_a_command_with_a_row_already_is_left_as_it_is():
    applied = [{"id": "C1", "op": "layers", "done": True, "note": "no boundary layers"}]
    GC.unused_rows([{"id": "C1", "op": "layers"}], applied)
    assert applied == [{"id": "C1", "op": "layers", "done": True, "note": "no boundary layers"}]
