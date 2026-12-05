# Responsibility: Verify LAD-cfd-tmp29: a flat band tetrahedron is mended where it is by gmsh's local optimisers on the band alone, and is the cube core's stop only when they leave one.
# Boundaries: a stand-in for gmsh; no mesher.
from __future__ import annotations

from meshpipeline.engines.bodyfit import hexcore_band as HBD


class _Gmsh:
    def __init__(self, fixes_at: str | None, broken: str | None = None):
        self.calls: list = []
        self.flat = 2
        self.fixes_at = fixes_at
        self.broken = broken
        outer = self

        class _mesh:
            @staticmethod
            def optimize(method, force=False, niter=1, dimTags=()):
                outer.calls.append((method, list(dimTags)))
                if method == outer.broken:
                    raise RuntimeError("optimiser stopped")
                if method == outer.fixes_at:
                    outer.flat = 0

        class _model:
            mesh = _mesh
        self.model = _model


def test_a_flat_band_cell_is_mended_on_the_band_alone(monkeypatch):
    g = _Gmsh(fixes_at="Netgen", broken="Relocate3D")
    monkeypatch.setattr(HBD, "_flat_band", lambda gm, size: gm.flat)
    rec: dict = {}
    assert HBD._mend_flat(g, 1.0, 7, rec) == 0
    assert [c[0] for c in g.calls] == ["Relocate3D", "Netgen"]          # stops once none is left
    assert all(c[1] == [(3, 7)] for c in g.calls)                      # the band's volume only
    assert rec["band_flat_mend"][0]["stopped"] and rec["band_flat_mend"][1] == {"method": "Netgen", "flat_left": 0}


def test_a_flat_cell_the_optimisers_leave_is_still_counted(monkeypatch):
    g = _Gmsh(fixes_at=None)
    monkeypatch.setattr(HBD, "_flat_band", lambda gm, size: gm.flat)
    rec: dict = {}
    assert HBD._mend_flat(g, 1.0, 3, rec) == 2 and rec["band_flat_tets_left"] == 2
    assert len(g.calls) == len(HBD.FLAT_MEND_METHODS)
