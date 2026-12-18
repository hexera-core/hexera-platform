# Responsibility: Verify RESULT-4 for a limit the user typed, in a real browser - the row of an ask past its limit ("Aspect ratio under 2.7: not fully met") is a jump like the run's own rows: it says "N elements past your limit" (the report's own count), rings and outlines those elements, frames them, and while it is chosen the histogram's line is the user's limit; on FEA tetrahedra and on a flow mesh's cells.
# Boundaries: the worker's own payloads - tetrahedra coloured by engines/fea_view_quality with the requirement report's rows made by engines/fea_requirements, linked by engines/gmsh/spec._link_rows; a flow mesh read by the snappy viewer with its manifest's requirement rows made from engines/cfd_cell_measures; only the network is stood in for. Screenshots when FEATURE_SHOTS names a folder.
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from conftest import assert_clean
from test_result_panel import _open
from test_worst_elements import _clear_of_card, _shot

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.foam_fixtures import ROW_SHEAR, ROW_SHEAR_NON_ORTHO_DEG, write_row_of_hexes  # noqa: E402
from tests.unit.render.test_quality_spread import _report_row, _tet_block  # noqa: E402

pytestmark = pytest.mark.ui


def _rows(live, job: str) -> dict:
    return live.evaluate(f"""(() => {{ const d = document.querySelector('#viewer-{job} .rp-notes'); d.open = true;
      return Object.fromEntries([...d.querySelectorAll('.rp-kind')].map(k => [k.dataset.row || (k.querySelector('b') || {{}}).textContent,
        {{tag: k.tagName, cnt: (k.querySelector('.rp-cnt') || {{}}).textContent || '',
          why: (k.querySelector('.rp-why') || {{}}).textContent || ''}}])); }})()""")


def _state(live, job: str) -> dict:
    return live.evaluate(f"""(() => {{ const v = document.getElementById('viewer-{job}'), h = window._vdbg['{job}:heat'];
      return {{sel: h.selection(), active: h.active(), hint: document.getElementById('v-hint-{job}').textContent,
               limit: !!v.querySelector('.rp-card .v-hist .hl'),
               words: (v.querySelector('.rp-card .v-hist .hw') || {{}}).textContent || '',
               over: (v.querySelector('.rp-card .rc-over') || {{}}).textContent || '',
               axis: (v.querySelector('.rp-card .rc-axis') || {{}}).textContent || '',
               rings: v.querySelectorAll('.v-selpts circle').length}}; }})()""")


def _fea_tets() -> tuple[dict, list]:
    from meshpipeline.engines.fea_view_quality import solid_fields
    from meshpipeline.engines.gmsh.spec import _link_rows
    from meshpipeline.engines.mesh_requirements import asked_rows
    from meshpipeline.render.viewer_pack import stl_response
    P, T, patches = _tet_block(4, corner=1.5)           # a few long, flat elements at one corner
    rep = [_report_row(P, T, "r1", "aspect_ratio", "<=", 2.7), _report_row(P, T, "r2", "min_angle", ">=", 30.0)]
    quality = {"requirements": {"rows": rep}}
    surf = stl_response({n: [[list(P[i]) for i in t] for t in tris] for n, tris in patches}, {}, "m")
    surf["quality_fields"] = solid_fields(P, T, patches, quality)
    rows = [{**r, "ok": False, "words": r["said"]} for r in asked_rows(quality)]
    surf["fea"] = {"elements": len(T), "summary": f"{len(T)} tetrahedra (4-node)",
                   "check": {"outcome": "concerns", "rows": rows}, "through_wall": {}, "hot_spots": []}
    _link_rows(surf, {"points": P, "cells": [T]})
    surf.update(is_mesh=True, cell_count=len(T), parts=[])
    return surf, rep


def test_a_typed_limit_on_tetrahedra_goes_to_the_elements_past_it(live):
    surf, rep = _fea_tets()
    n_ar, n_ang = rep[0]["outside"], rep[1]["outside"]
    assert n_ar > 0 and n_ang > 0
    job = "tl-fea"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": [], "outcome": "asks_not_met",
                            "asks": {"missed": 2, "total": 2}})
    rows = _rows(live, job)
    assert {k: rows["asked_r1"][k] for k in ("tag", "cnt")} == {"tag": "BUTTON", "cnt": f"{n_ar} elements past your limit"}, rows
    assert {k: rows["asked_r2"][k] for k in ("tag", "cnt")} == {"tag": "BUTTON", "cnt": f"{n_ang} elements past your limit"}, rows
    # the count is said once: the row's words keep their share, not the count again (dev 14 Dec, "(12)")
    for key, n in (("asked_r1", n_ar), ("asked_r2", n_ang)):
        assert f"({n})" not in rows[key]["why"] and f"({n:,})" not in rows[key]["why"], rows[key]
    heat = f"window._vdbg['{job}:heat']"
    live.evaluate(f"document.querySelector('#viewer-{job} button.rp-past[data-row=asked_r1]').click()")
    live.wait_for(f"{heat}.selection() && !{heat}.flying()", timeout=10, what="the glide to the typed limit")
    on = _state(live, job)
    # the aspect ratio coloured at the user's 2.7: its line, its count, each element placed
    assert on["active"] == "aspect_ratio" and on["sel"]["points"] == n_ar and on["limit"], on
    assert on["hint"] == f"{n_ar} elements past your limit · Esc to go back", on
    assert on["over"].replace(" under ", " past ").replace(" over ", " past ") == f"{n_ar} elements past your limit", on
    total = surf["quality_fields"]["asks"]["r1"]["spread"]["n"]
    assert on["words"] == "" and on["axis"].count("limit") == 1, on
    _clear_of_card(live, job)
    _shot(live, "result4_typed_limit_tets.png")
    # the corner-angle limit: no map colours it - its elements are ringed, framed, counted the same
    live.evaluate(f"document.querySelector('#viewer-{job} button.rp-past[data-row=asked_r2]').click()")
    live.wait_for(f"{heat}.selection() && !{heat}.flying()", timeout=10, what="the glide to the angles")
    ang = _state(live, job)
    assert ang["sel"]["key"] == "asked_r2" and ang["sel"]["points"] == n_ang and ang["rings"] == n_ang, ang
    assert ang["hint"].startswith(f"{n_ang} elements past your limit"), ang
    live.press("Escape", vk=27)
    live.wait_for(f"!{heat}.selection()", what="back")
    assert_clean(live, "a typed limit on tetrahedra")


def _flow(ws: Path) -> tuple[dict, dict]:
    from meshpipeline.engines import cfd_cell_measures as CM
    from meshpipeline.engines.cfd_requirements import _limit_row
    from meshpipeline.engines.snappy.viewer import polymesh_viewer
    write_row_of_hexes(ws / "constant" / "polyMesh", shear_last_y=ROW_SHEAR)
    figs = CM.measure(ws)
    lim = {"measure": "non_orthogonality", "op": "<=", "target": 5.0, "share": 0.0, "outer": None}
    row = {"id": "n1", "field": "limit:non_orthogonality", "asked": "non-orthogonality under 5°", "op": "<=",
           **_limit_row(lim, {}, figs, int(figs["n_cells"]), {})}         # the flow route's own row
    (ws / "mesh_manifest.json").write_text(json.dumps({"quality": {"requirements": {"rows": [row]}}}))
    surf = polymesh_viewer(ws, roles={"wall": "wall", "inlet": "inlet", "outlet": "outlet"}, units="m")
    surf.update(is_mesh=True, cell_count=3, parts=[],
                quality={"cells": 3, "faces": 16, "engine": "snappy", "units": "m",
                         "max_non_ortho": round(ROW_SHEAR_NON_ORTHO_DEG, 1),
                         "max_skewness": round(surf["quality_fields"]["metrics"]["skewness"]["max"], 3)})
    return surf, row


def test_a_typed_limit_on_a_flow_mesh_draws_its_own_line_while_chosen(live, tmp_path):
    surf, row = _flow(tmp_path)
    n = row["outside"]
    a = surf["quality_fields"]["asks"]["n1"]
    assert n > 0 and a["spread"]["past"] == n and surf["quality_fields"]["metrics"]["non_ortho"]["limit"] > 5.0
    job = "tl-cfd"
    _open(live, job, surf, {"metrics": {"pass": True}, "files": [], "notes": [],
                            "withNotes": [row["asked"]], "outcome": "asks_not_met", "asks": {"missed": 1, "total": 1}})
    rows = _rows(live, job)
    cnt = f"{n} cell{'s' if n != 1 else ''} past your limit"
    assert {k: rows["ask:n1"][k] for k in ("tag", "cnt")} == {"tag": "BUTTON", "cnt": cnt}, rows
    heat = f"window._vdbg['{job}:heat']"
    live.evaluate(f"document.querySelector('#viewer-{job} button.rp-past[data-row=\"ask:n1\"]').click()")
    live.wait_for(f"{heat}.selection() && !{heat}.flying()", timeout=10, what="the glide")
    on = _state(live, job)
    sp = a["spread"]
    assert on["active"] == "non_ortho" and on["sel"]["points"] == n and on["limit"], on
    # the scale is graded at the user's limit while the row is chosen: one limit on the scale, the line and the red
    # (the key writes the limit as the spread under the card does: "5°", the axis's "limit 5°")
    assert live.evaluate(f"document.querySelector('#viewer-{job} .v-legend .lim').textContent") == "5°"
    # the histogram's line and words are the user's 5 degrees while the row is chosen (the map's own bar is the mesher's, 70)
    assert "limit 5°" in on["axis"] and on["over"].replace(" under ", " past ").replace(" over ", " past ") == cnt, on
    assert live.evaluate(f"{heat}.spread('non_ortho').past") == n
    assert on["hint"] == f"{cnt} · Esc to go back", on
    _clear_of_card(live, job)
    _shot(live, "result4_typed_limit_flow.png")
    live.press("Escape", vk=27)
    live.wait_for(f"!{heat}.selection()", what="back")
    # back: the map's own spread and words again
    assert live.evaluate(f"{heat}.spread('non_ortho').past") == surf["quality_fields"]["metrics"]["non_ortho"]["spread"]["past"]
    assert_clean(live, "a typed limit on a flow mesh")
