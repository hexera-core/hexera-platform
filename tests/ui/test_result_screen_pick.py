# Responsibility: Verify in a real browser addendum 2's result-screen pick: a face picked on the delivered mesh (a plain
# click, or the browser tier's window._vdbg.facepick.pickAt) is a chip in the chat box in plain words ("Face 31 on
# Board:1") and nothing else - no panel, row or input box of its own. The chip's ✕ drops the face, a second click on
# it drops it too, a chat send carries it (chips.payload) and leaves it picked.
# Boundaries: the shipped ui/js/viewer/mesh_pick.js bound to a stand-in scene in the page; the server's face-under-a-
# click answer (POST /simulation/{job}/faces/at) is stubbed in the page's fetch; no run, no real mesh.
from __future__ import annotations

HARNESS = """(async () => {
  const { loadVtk } = await import('/static/js/viewer/scene/vtk_load.js');
  await loadVtk();
  const chips = await import('/static/js/shell/chips.js');
  const mp = await import('/static/js/viewer/mesh_pick.js');
  const job = 'T1';
  const box = document.createElement('div'); box.id = 'viewer-' + job; document.body.appendChild(box);
  const host = document.createElement('div'); box.appendChild(host);
  const b64 = (arr) => btoa(String.fromCharCode(...new Uint8Array(arr.buffer)));
  const face = { id: 'Face_31', label: 'Board:1 face 31 · flat 40 × 25 mm',
                 sig: { area_m2: 0.001, centroid_m: [0.02, 0.01, 0], normal: [0, 0, 1] },
                 highlight: { points_b64: b64(new Float32Array([0, 0, 0, 0.04, 0, 0, 0, 0.025, 0])),
                              tris_b64: b64(new Uint32Array([0, 1, 2])), units: 'm' } };
  const real = window.fetch;
  window.fetch = async (url, init) => String(url).includes('/faces/at')
    ? new Response(JSON.stringify(face), { status: 200, headers: { 'content-type': 'application/json' } })
    : real(url, init);
  const actors = [];
  mp.bindMeshPick({ job, host, ren: { addActor: (a) => actors.push(a), removeActor: (a) => actors.splice(actors.indexOf(a), 1) },
    rw: { render() {} }, entries: [{ pd: null, patch: 'Face_31' }], pickCell() {}, cellCenter: () => [0, 0, 0],
    cellNormal: () => [0, 0, 1], units: 'm', maxFlags: 6, ignore: '.none', hint() {}, clickFree: () => true });
  const pick = () => window._vdbg.facepick.pickAt({ point: [0.01, 0.005, 0], normal: [0, 0, 1] });
  const faceChips = () => chips.items('chat').filter((i) => i.kind === 'face');
  const out = {};
  out.first = await pick();
  out.chip = faceChips().map((i) => [i.label, i.value]);
  out.payload = chips.payload('chat').faces;
  out.lit = actors.length;
  // nothing of its own on the result screen: no input box, no rows - only the chip in the chat box
  out.ownUi = box.querySelectorAll('input, textarea, button, .v-flag, .v-flags, .v-done, .v-review').length;
  chips.remove('chat', faceChips()[0].key);                       // the chip's ✕
  out.afterX = [faceChips().length, actors.length];
  out.again = await pick();
  chips.clear('chat', { keys: [] });                              // a chat send leaves a sticky face chip
  out.afterSend = faceChips().length;
  out.drop = await pick();                                        // a click on a picked face: dropped
  out.afterDrop = [faceChips().length, actors.length];
  window.fetch = real;
  box.remove();
  return out;
})()"""


def test_a_face_picked_on_the_delivered_mesh_is_a_chat_chip_only(live):
    got = live.evaluate(HARNESS)
    assert got["first"] == {"picked": "Face_31"}, got
    assert got["chip"] == [["Face 31 on Board:1", {"id": "Face_31", "label": "Board:1 face 31 · flat 40 × 25 mm"}]], got
    assert got["payload"] == [{"id": "Face_31", "label": "Board:1 face 31 · flat 40 × 25 mm"}], got
    # one face lit once: its accent wash and its fine outline (viewer/face_pick.lightOn), nothing else
    assert got["lit"] == 2 and got["ownUi"] == 0, got
    assert got["afterX"] == [0, 0], got
    assert got["again"] == {"picked": "Face_31"} and got["afterSend"] == 1, got
    assert got["drop"] == {"dropped": "Face_31"} and got["afterDrop"] == [0, 0], got


def test_the_result_screen_has_no_picked_faces_panel(live):
    got = live.evaluate("""(async () => {
      const v = await import('/static/js/viewer/viewer.js');
      const dz = await import('/static/js/viewer/dispute.js');
      return { viewer: Object.keys(v), dispute: Object.keys(dz) };
    })()""")
    for gone in ("changesHtml", "bindChanges"):
        assert gone not in got["viewer"], got
    for gone in ("sendChange", "registerDraft", "activeDraft", "onDraft", "registerChangeBox", "revisionMarks"):
        assert gone not in got["dispute"], got
