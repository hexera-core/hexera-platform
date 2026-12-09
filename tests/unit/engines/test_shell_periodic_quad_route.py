"""SHMESH-165: a quad route stopped on a periodic face re-makes that face rather than falling back for the part."""
from __future__ import annotations

from meshpipeline.engines.gmsh import shell_adapter as SA


def test_the_periodic_face_the_quad_route_stopped_on_is_named():
    tag_of = {14: 3, 7: 0}
    assert SA.QUAD_PERIODIC_RESPLINE is True
    done = {"kept": 0, "why": {"gmsh: Impossible to mesh periodic surface 14": 1}}
    assert SA._periodic_named(done, tag_of) == 3
    # read from the per-face stops too
    assert SA._periodic_named({"stops": [{"face": 7, "error": "Impossible to mesh periodic surface 7"}]}, tag_of) == 0
    # a face not of this model, or another failure: nothing named (the part falls back as before)
    assert SA._periodic_named({"why": {"Impossible to mesh periodic surface 99": 1}}, tag_of) is None
    assert SA._periodic_named({"why": {"the quad mesher crashed": 1}}, tag_of) is None
    assert SA._periodic_named({}, tag_of) is None
