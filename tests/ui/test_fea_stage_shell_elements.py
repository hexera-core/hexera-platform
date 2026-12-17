# Responsibility: Verify SHSTAGE-8 on the FEA stage in a real browser, read-only (INFO-ONLY, 17 Dec): a shell's line
# says its elements - "Elements Quads" - where the server starts them (the settings' switch, the notes), and the part
# goes on with no element pick of the panel's (the server settles from the settings and the words; "use triangles"
# said in the chat changes it). No line for a solid or a shell that cannot be made.
# Boundaries: the shell views are the server's shapes (application/shell_elements.view), built here; only the network
# is stood in for.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean
from test_fea_stage_mesh_as import _check, _open, _proceed, _ready, _shell

from meshpipeline.application import shell_elements as SE

pytestmark = pytest.mark.ui


def _with(view: dict, standard: dict | None = None, said: str = "") -> dict:
    msgs = [{"role": "user", "content": said}] if said else []
    return {**view, "elements": SE.view(view, msgs, standard=standard)}


def _el(live, sid: str) -> dict:
    return live.evaluate(f"""(() => {{
      const root = document.getElementById('gstage-{sid}');
      const box = root.querySelector('.fea-sec-shell .fea-el');
      return {{shown: !!box, text: box ? box.textContent.trim() : '',
               inHead: !!root.querySelector('.fea-sec-shell .fea-sec-head .fea-el'),
               controls: box ? box.querySelectorAll('input, select, button, label').length : 0,
               value: box ? (box.querySelector('.fea-el-v') || {{}}).textContent : ''}}; }})()""")


def test_a_shell_line_says_its_elements_and_sends_no_pick(live):
    """No settings, no notes: Quads, said; a redraw keeps the line; the part goes on with no element pick."""
    sid = "elfree"
    _open(live, sid, _check(_with(_shell("measuring"))), go=True)
    s = _el(live, sid)
    assert s["shown"] and s["inHead"] and s["controls"] == 0 and s["text"] == "ElementsQuads", s
    live.evaluate(f"window.__stages['{sid}'].update({json.dumps(_check(_with(_ready())))})")
    live.wait_for(f"window._vdbg['gstage:{sid}'].shell().shown", timeout=30, what="the mid-surface to be drawn")
    assert _el(live, sid)["value"] == "Quads"
    assert "fea_shell_elements" not in _proceed(live, sid)
    assert_clean(live, "a shell's elements said")


def test_the_line_starts_on_the_settings_switch_and_on_the_notes(live):
    sid = "elstart"
    _open(live, sid, _check(_with(_ready(), {"text": "", "shell_elements": "triangles"})))
    assert _el(live, sid)["value"] == "Triangles"
    sid = "elnotes"
    _open(live, sid, _check(_with(_ready(), {"text": "x"}, said="shell mesh, use triangles for shells")))
    assert _el(live, sid)["value"] == "Triangles"
    assert_clean(live, "the line starting on settings and notes")


def test_no_line_without_a_shell(live):
    sid = "elnone"
    _open(live, sid, _check(None), go=True)
    assert not _el(live, sid)["shown"]
    assert "fea_shell_elements" not in _proceed(live, sid)
    sid = "elsolid"
    _open(live, sid, _check(_shell("ready", mesh_as="solid", label="Solid", reason="No plate here.")))
    assert not _el(live, sid)["shown"]
    assert_clean(live, "a stage with no shell line")
