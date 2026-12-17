# Responsibility: Verify on the FEA stage in a real browser that a CAD file with no solid, while it is still being read
# as a surface (SURF-18), shows no stop and no way out: it waits (nothing is sent), one quiet line says the file is
# being read as a surface and that this takes a few minutes, and the shell fold says it is reading the surface (never
# "you can proceed now"). When the reading lands the same panel follows in place, the line goes, the surface line
# shows, and the part goes on by itself (INFO-ONLY, 17 Dec: nothing to press).
# Boundaries: the views are the server's shapes, built here from application/surface_check's own words; the skin is
# the mesh-as test's tube. Only the network is stood in for.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_fea_stage_mesh_as import _open, _proceed

from meshpipeline.application import surface_check

pytestmark = pytest.mark.ui


def _fold(pending: bool) -> dict:
    return {"question": "Mesh as", "state": "measuring" if pending else "ready", "said": "shell", "said_words": "",
            "mesh_as": "shell", "surface": True, "by": "surface file",
            "label": surface_check.PENDING_LABEL if pending else "This file is a surface, not a solid. It is meshed as "
            "a shell, 2 mm thick.", "reason": "", "measuring_words": surface_check.PENDING_MEASURING if pending else "",
            "bodies": [], "not_shelled": [], "open_edges": 0, "open_at_mm": [], "overlay": False}


def _check(pending: bool) -> dict:
    fea = {"question": "Is this your part and are the units right?", "bodies": 0, "clean": False,
           "clean_summary": "The surface is not closed.", "single_part_only": "", "way_out": "",
           "blocked_kind": surface_check.PENDING_KIND if pending else "", "can_proceed": not pending,
           "waiting": surface_check.PENDING_WORDS if pending else "", "measure": None,
           "clean_short": surface_check.PENDING_SHORT if pending else surface_check.CLEAN_SHORT,
           "clean_details": [], "shell": _fold(pending)}
    return {"status": "scouted" if pending else "ready", "named": not pending, "skin": True, "pictures": [],
            "proposal": {"part": "panel", "input_kind": "body-surface", "size_mm": [300.0, 100.0, 100.0],
                         "unit": "mm", "unit_basis": "file", "notes": [], "openings": [], "faces": [], "holes": []},
            "fea": fea}


def _seen(live, sid: str) -> dict:
    return live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}'), b = root.querySelector('.fea-blocked');
      return {{waiting: b ? b.classList.contains('fea-waiting') : null, line: b ? b.textContent : '',
               proceed: !!root.querySelector('.gc-proceed'), sent: !!(window.__confirmed || {{}})['{sid}'],
               sum: (root.querySelector('.fea-sec-shell .fea-sec-sum') || {{}}).textContent || '',
               panel: root.querySelector('.fea-panel').textContent}}; }})()""")


def test_a_surface_still_being_read_waits_with_no_dead_end(live):
    sid = "feasurfwait"
    _open(live, sid, _check(True), go=True)
    s = _seen(live, sid)
    assert s["waiting"] is True and s["line"] == surface_check.PENDING_WORDS, s
    assert not s["proceed"] and not s["sent"], s
    assert s["sum"].strip() == "reading the surface…"
    # No dead end: nothing tells the user to wait for "coming" work, proceed early or upload again
    panel = s["panel"]
    assert "coming" not in panel and "proceed now" not in panel and "upload" not in panel.lower()
    # the reading lands: the same panel follows in place, and the part goes on by itself
    live.evaluate(f"window.__stages['{sid}'].update({json.dumps(_check(False))})")
    assert _proceed(live, sid) is not None
    s = _seen(live, sid)
    assert s["waiting"] is None and "It is meshed as a shell" in s["panel"], s
    assert_clean(live, "a surface stage that waited for its reading")
