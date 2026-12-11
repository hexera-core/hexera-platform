# Responsibility: Verify on the FEA stage in a real browser that what reading the file says (RHINO-2: a Rhino model's
# objects carried as their triangles or left out) is shown under the check, open, and follows in place when it lands.
# Boundaries: the view is the server's shape (application/fea_check.fea_view's file_notes); only the network is stood in.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_fea_stage_mesh_as import _open

pytestmark = pytest.mark.ui

NOTE = "1 of 2 objects in this Rhino file is a mesh; it is meshed from its triangles."


def _check(notes: list[str]) -> dict:
    fea = {"question": "Is this your part and are the units right?", "bodies": 2, "clean": True,
           "clean_summary": "", "single_part_only": "", "way_out": "", "blocked_kind": "", "can_proceed": True,
           "waiting": "", "measure": None, "clean_short": "Clean", "clean_details": [], "warnings": []}
    if notes:
        fea["file_notes"] = notes
    return {"status": "ready", "named": True, "skin": True, "pictures": [],
            "proposal": {"part": "mixed", "input_kind": "body-surface", "size_mm": [80.0, 30.0, 20.0],
                         "unit": "mm", "unit_basis": "file", "notes": [], "openings": [], "faces": [], "holes": []},
            "fea": fea}


def _notes(live, sid: str) -> dict:
    return live.evaluate(f"""(() => {{
      const box = document.querySelector('#gstage-{sid} .fea-file-notes');
      return {{there: !!box, hidden: !box || box.hidden || box.offsetParent === null,
               text: box ? box.innerText : ''}}; }})()""")


def test_the_files_reading_is_said_under_the_check(live):
    sid = "feafilenotes"
    _open(live, sid, _check([]))
    s = _notes(live, sid)
    assert s["there"] and s["hidden"] and not s["text"].strip()
    live.evaluate(f"window.__stages['{sid}'].update({json.dumps(_check([NOTE]))})")
    live.wait_for(f"(document.querySelector('#gstage-{sid} .fea-file-notes') || {{}}).hidden === false",
                  timeout=20, what="the reading's note to show")
    s = _notes(live, sid)
    assert not s["hidden"] and NOTE in s["text"] and s["text"].startswith("Note")
    assert_clean(live, "an FEA stage with a note from reading the file")
