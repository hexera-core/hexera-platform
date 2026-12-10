"""AILOOP-1/2/3: the finder, the pictures and the decision, on small synthetic meshes made here."""
from __future__ import annotations

import asyncio
import json
import math

import numpy as np

from meshpipeline.engines import shell_ai_decide as D
from meshpipeline.engines import shell_ai_find as F
from meshpipeline.engines import shell_ai_pictures as P
from meshpipeline.engines.shell_mesh import ShellMesh


def _mesh(xyz, quads, trias=()) -> ShellMesh:
    quads = np.asarray(quads, dtype=np.int64).reshape(-1, 4)
    trias = np.asarray(trias, dtype=np.int64).reshape(-1, 3)
    n = len(quads) + len(trias)
    return ShellMesh(xyz=np.asarray(xyz, dtype=float), quads=quads, trias=trias, wall=np.ones(n),
                     mid=["Mid_1"] * n, part=["Part_1"] * n)


def grid(nx: int = 10, ny: int = 10, h: float = 2.0, *, split=(), drop=()) -> ShellMesh:
    """A flat nx x ny quad grid (h mm); quads in `split` (i, j) become two triangles, those in `drop` are left out."""
    xyz = [(i * h, j * h, 0.0) for j in range(ny + 1) for i in range(nx + 1)]

    def v(i, j):
        return j * (nx + 1) + i
    quads, trias = [], []
    for j in range(ny):
        for i in range(nx):
            q = [v(i, j), v(i + 1, j), v(i + 1, j + 1), v(i, j + 1)]
            if (i, j) in drop:
                continue
            if (i, j) in split:
                trias += [[q[0], q[1], q[2]], [q[0], q[2], q[3]]]
            else:
                quads.append(q)
    used = sorted({x for el in quads + trias for x in el})
    remap = {old: k for k, old in enumerate(used)}
    return _mesh([xyz[u] for u in used], [[remap[x] for x in q] for q in quads],
                 [[remap[x] for x in t] for t in trias])


def polar(rings: int = 4, n: int = 16, r0: float = 5.0, dr: float = 2.0) -> ShellMesh:
    """A round hole of radius r0 with `rings` full quad rings round it."""
    xyz = [(r0 + k * dr) * np.array([math.cos(2 * math.pi * a / n), math.sin(2 * math.pi * a / n), 0.0])
           for k in range(rings + 1) for a in range(n)]
    quads = [[k * n + a, k * n + (a + 1) % n, (k + 1) * n + (a + 1) % n, (k + 1) * n + a]
             for k in range(rings) for a in range(n)]
    return _mesh(xyz, quads)


# ------------------------------------------------------------------------------------------------ finder
def test_a_clean_grid_flags_nothing():
    f = F.find(grid())
    assert f.regions == []
    assert f.summary["trias"] == 0 and f.summary["irregular_inside_nodes"] == 0
    assert f.summary["holes"] == 0


def test_triangles_are_flagged_worst_first_with_facts():
    f = F.find(grid(split={(4, 4), (4, 5)}))
    assert f.summary["trias"] == 4
    r = f.regions[0]
    tri_ids = {e for e in r.core if e >= len(f.badness) - 4}
    assert len(tri_ids) == 4                       # all four triangles are in the worst region
    assert set(r.core) <= set(r.elements)          # the area to redo holds the flagged ones
    assert any("triangles" in s for s in r.facts)
    assert r.signature and len(r.signature) == 16


def test_findings_are_repeatable():
    a = F.find(grid(split={(2, 3), (7, 7)}))
    b = F.find(grid(split={(2, 3), (7, 7)}))
    assert [(r.signature, r.score, r.elements) for r in a.regions] == \
           [(r.signature, r.score, r.elements) for r in b.regions]


def test_a_hole_with_full_rings_is_counted():
    f = F.find(polar(rings=4))
    assert len(f.holes) == 1
    h = f.holes[0]
    assert h.state == "full" and h.rings == F.MAX_RINGS
    assert abs(h.across_mm - 10.0) < 0.1


def test_a_square_hole_in_a_grid_has_no_clean_ring():
    f = F.find(grid(drop={(4, 4), (4, 5), (5, 4), (5, 5)}))
    assert len(f.holes) == 1
    assert f.holes[0].rings == 0 and f.holes[0].state == "broken"


def test_regions_do_not_cross_a_cad_face():
    m = grid(split={(4, 4), (5, 4)})
    labels = ["A" if F.element_geometry(m, F.conn_of(m))[0][e][0] < 10.0 else "B" for e in range(m.n_elements)]
    f = F.find(m, labels=labels)
    for r in f.regions:
        assert len({labels[e] for e in r.elements}) == 1


# ------------------------------------------------------------------------------------------------ pictures
def test_pictures_are_repeatable_byte_for_byte():
    m = grid(split={(4, 4)})
    f = F.find(m)
    a = P.region_pictures(m, f.regions[0], knots=np.flatnonzero(f.irregular), label="R1")
    b = P.region_pictures(m, f.regions[0], knots=np.flatnonzero(f.irregular), label="R1")
    assert a.close and a.context
    assert a.close == b.close and a.context == b.context
    assert a.close[:8] == b"\x89PNG\r\n\x1a\n"


# ------------------------------------------------------------------------------------------------ decision
MENU = {
    "remesh_rows": {"description": "rows", "args": {
        "region": {"type": "Region"}, "n_u": {"type": "int | None", "default": None, "range": "1-200"}}},
    "remesh_free": {"description": "free", "args": {
        "region": {"type": "Region"}, "size_mm": {"type": "float | None", "default": None, "range": "> 0"}}},
    "set_hole_rings": {"description": "rings", "args": {
        "hole": {"type": "list[int]"}, "rings": {"type": "int", "range": "1-4"}}},
    "smooth": {"description": "smooth", "args": {
        "region": {"type": "Region"}, "iterations": {"type": "int", "default": 5, "range": "1-50"}}},
}


def _region(four=True):
    m = grid(split={(4, 4)})
    r = F.find(m).regions[0]
    r.four_sided = four
    return r


def test_validate_takes_a_good_answer():
    clean, problems = D.validate({"verdict": "fix", "tool": "set_hole_rings", "args": {"hole": "h1", "rings": 2},
                                  "reason": "ring it", "sure": True}, MENU, _region(), {"H1"})
    assert problems == []
    assert clean["args"] == {"hole": "H1", "rings": 2}


def test_validate_names_every_problem():
    r = _region()
    _c, p = D.validate({"verdict": "fix", "tool": "explode", "reason": "", "sure": True}, MENU, r, set())
    assert p and "explode" in p[0]
    _c, p = D.validate({"verdict": "fix", "tool": "smooth", "args": {"iterations": 99}, "reason": "",
                        "sure": True}, MENU, r, set())
    assert p and "outside 1-50" in p[0]
    _c, p = D.validate({"verdict": "fix", "tool": "set_hole_rings", "args": {"hole": "H9", "rings": 1},
                        "reason": "", "sure": True}, MENU, r, {"H1"})
    assert p and "H9" in p[0]
    _c, p = D.validate({"verdict": "fix", "tool": "remesh_rows", "box": {"centre_xyz": [1e6, 0, 0], "u_dir": [1, 0, 0],
                        "half_u_mm": 3, "half_v_mm": 3}, "reason": "", "sure": True}, MENU, r, set())
    assert p and "too far" in p[0]


class _Reply:
    def __init__(self, args: dict, attempts: int = 1):
        from meshpipeline.contracts.model_inference import ModelRoundResult, ProviderAttemptInfo, ToolCallRequest
        self.r = ModelRoundResult(tool_calls=(ToolCallRequest("call_1", "decide", json.dumps(args)),),
                                  provider=ProviderAttemptInfo(attempts=attempts, provider="x", model="m"),
                                  input_tokens=100, output_tokens=20)


def _decide(call, region, holes=()):
    usage = D.Usage()
    d = asyncio.run(D.decide(region=region, summary_words="s", holes=list(holes), notes="", history=[],
                             close_png=b"", context_png=b"", menu=MENU, geometry="0" * 24, usage=usage,
                             call=call, user_id="u1"))
    return d, usage


def test_model_down_gives_the_code_choice():
    async def down(**_kw):
        raise RuntimeError("provider down")
    d, usage = _decide(down, _region(four=True))
    assert (d.source, d.tool, d.verdict) == ("fallback", "remesh_rows", "fix")
    d, _u = _decide(down, _region(four=False))
    assert d.tool == "remesh_free"
    assert usage.failed == 1


def test_an_unsure_answer_is_kept_and_said():
    async def unsure(**_kw):
        return _Reply({"verdict": "need_tool", "wanted": "rows on both faces", "reason": "maybe", "sure": False}).r
    d, usage = _decide(unsure, _region(four=False))
    assert d.source == "model" and d.verdict == "need_tool" and d.sure is False
    assert usage.asked == 1 and usage.input_tokens == 100


def test_an_invalid_answer_gives_the_code_choice():
    async def invalid(**_kw):
        return _Reply({"verdict": "fix", "tool": "no_such_tool", "reason": "x", "sure": True}).r
    d, _u = _decide(invalid, _region(four=False))
    assert d.source == "fallback" and d.tool == "remesh_free"


def test_a_good_answer_is_used():
    async def good(**_kw):
        return _Reply({"verdict": "fix", "tool": "smooth", "args": {"iterations": 8}, "reason": "even it out",
                       "sure": True}).r
    d, _u = _decide(good, _region())
    assert (d.source, d.tool, d.args, d.reason) == ("model", "smooth", {"iterations": 8}, "even it out")


def test_the_same_question_is_answered_from_the_record():
    """Through the product's decision cache: the second identical question costs no model call."""
    from meshpipeline.contracts import model_inference as mi
    from meshpipeline.contracts.decision_cache import CachingModelRouter, MemoryDecisions

    class Inner:
        calls = 0

        async def call_reviewer_with_tools(self, messages, tools, job_id="", user_id="", parallel_tool_calls=None,
                                           on_reasoning=None):
            Inner.calls += 1
            return _Reply({"verdict": "fix", "tool": "smooth", "args": {"iterations": 3}, "reason": "even it out",
                           "sure": True}).r

    saved = mi._router
    try:
        mi.set_model_router(CachingModelRouter(Inner(), model_of=lambda s: "m", store=MemoryDecisions(),
                                               mode="reuse"))
        r = _region()
        d1, u1 = _decide(None, r)
        d2, u2 = _decide(None, r)
    finally:
        mi._router = saved
    assert Inner.calls == 1
    assert (d1.tool, d1.args) == (d2.tool, d2.args)
    assert d1.source == "model" and d2.source == "record"
    assert u2.asked == 0 and u2.replayed == 1


def test_the_key_line_survives_the_cache_noise_rule():
    from meshpipeline.contracts.decision_cache import _canon_text
    line = D.key_line(geometry="ab12cd34ef56ab12cd34ef56", region_sig="0123456789abcdef", menu=MENU,
                      prompt="decide")
    assert _canon_text(line) == line


def test_a_tear_is_a_slit_not_a_hole():
    """Elements above a line through the grid use their own copies of the line's inner nodes: a tear."""
    m = grid()
    X = [tuple(p) for p in m.xyz]
    tear = [k for k, p in enumerate(X) if abs(p[1] - 10.0) < 1e-9 and 4.0 < p[0] < 14.0]
    copy = {}
    for k in tear:
        copy[k] = len(X)
        X.append(X[k])
    quads = [[copy.get(v, v) if F.element_geometry(m, F.conn_of(m))[0][e][1] > 10.0 else v for v in q]
             for e, q in enumerate(m.quads.tolist())]
    f = F.find(_mesh(X, quads))
    assert [h.kind for h in f.holes] == ["slit"] and f.holes[0].label == "S1"
    assert f.summary["holes"] == 0 and f.summary["slits"] == ["S1"]
    assert "slits" in F.summary_words(f.summary)


def test_one_region_per_hole_however_many_flagged_spots_touch_it():
    m = grid(16, 16, split={(6, 7), (9, 8), (7, 9), (8, 6)}, drop={(7, 7), (8, 7), (7, 8), (8, 8)})
    f = F.find(m)
    # (the hole's own area, or the one panel area it is folded into - AILOOP-12)
    holes = [r for r in f.regions if r.kind in ("hole", "panel_rows")]
    assert len(holes) == 1 and holes[0].holes == ["H1"]
    assert sum(1 for r in f.regions if "H1" in r.holes) == 1


def test_a_narrow_strip_between_feature_lines_is_one_region_along_its_length():
    m = grid(40, 3, split={(5, 1), (30, 1)})
    labels = ["strip"] * m.n_elements
    f = F.find(m, labels=labels)
    assert len(f.regions) == 1 and f.regions[0].kind in ("strip", "panel")
    assert len(f.regions[0].elements) == m.n_elements


def test_only_the_example_sheets_for_the_areas_kind_are_sent(tmp_path, monkeypatch):
    import json as _json
    from types import SimpleNamespace

    from meshpipeline.engines import shell_ai_decide as D
    for t in ("core", "holes", "joins"):
        (tmp_path / f"sheet_{t}.png").write_bytes(t.encode())
    (tmp_path / "examples.json").write_text(_json.dumps(
        {"examples": [], "sheets": {t: f"sheet_{t}.png" for t in ("core", "holes", "joins")}}))
    monkeypatch.setattr(D, "EXAMPLES_DIR", tmp_path)
    hole = SimpleNamespace(kind="hole", holes=["H1"], faces=["f1"])
    joint = SimpleNamespace(kind="junction", holes=[], faces=["f1", "f2"])
    panel = SimpleNamespace(kind="panel", holes=[], faces=["f1"])
    assert D.themes_for(hole) == ("core", "holes") and D.themes_for(joint) == ("core", "joins")
    assert D.themes_for(panel) == ("core",)
    assert D.reference_sheets(D.themes_for(hole)) == [b"core", b"holes"]
    assert len(D.reference_sheets()) == 3
    assert D._reference_content(False, ("core",)) == []


def test_a_hole_area_is_kept_however_low_it_ranks():
    far = {(i, j) for i in range(10, 15) for j in range(10, 15) if (i + j) % 2 == 0}
    mesh = grid(16, 16, split=far | {(12, 2), (2, 12)}, drop={(2, 2)})
    f = F.find(mesh, max_regions=1)
    # (its own area, or the panel area it is folded into when the panel is not laid as rows - AILOOP-12)
    assert any((r.kind == "hole" and r.hole == "H1") or (r.kind == "panel_rows" and "H1" in r.holes)
               for r in f.regions)
