# Responsibility: Verify in a real browser CHAT-llm13's result-screen pick: a face picked on the delivered mesh (a plain
# click, "Pick faces", or the browser tier's window._vdbg.facepick.pickAt) is ALSO the chip above the chat box, as at
# the plan step - one selection, two uses: the chip's ✕ drops the face, a chat send takes the chip and leaves the face
# picked, a click on it again then brings its chip back, and Send change spends the chips with the change.
# A change asked in the chat at those faces (CHAT-llm13 send_back_change) then runs as one sent from the Changes box: the
# mesh held as "being changed" (the pill, the "Current mesh" header), the faces it went on as the marks the new mesh
# rings, and the run attached as a change - dispute.adoptChange, the one path the composer's `change_of` reply takes.
# Boundaries: the shipped ui/js/viewer/changes.js bound to a stand-in scene in the page; the server's face-under-a-click
# answer (POST /simulation/{job}/faces/at) is stubbed in the page's fetch; no run, no real mesh.
from __future__ import annotations

HARNESS = """(async () => {
  const { loadVtk } = await import('/static/js/viewer/scene/vtk_load.js');
  await loadVtk();
  const chips = await import('/static/js/shell/chips.js');
  const ch = await import('/static/js/viewer/changes.js');
  const job = 'T1';
  const box = document.createElement('div'); box.id = 'viewer-' + job;
  box.innerHTML = ch.changesHtml(job); document.body.appendChild(box);
  const host = document.createElement('div'); box.appendChild(host);
  const b64 = (arr) => btoa(String.fromCharCode(...new Uint8Array(arr.buffer)));
  const face = { id: 'Face_31', label: 'Face 31 · flat 40 × 25 mm',
                 sig: { area_m2: 0.001, centroid_m: [0.02, 0.01, 0], normal: [0, 0, 1] },
                 highlight: { points_b64: b64(new Float32Array([0, 0, 0, 0.04, 0, 0, 0, 0.025, 0])),
                              tris_b64: b64(new Uint32Array([0, 1, 2])), units: 'm' } };
  const real = window.fetch;
  window.fetch = async (url, init) => String(url).includes('/faces/at')
    ? new Response(JSON.stringify(face), { status: 200, headers: { 'content-type': 'application/json' } })
    : real(url, init);
  ch.bindChanges({ job, box, host, ren: { addActor() {}, removeActor() {}, getActors: () => [] }, rw: { render() {} },
    cam: {}, overlay: { anchor: () => () => {}, each() {} }, entries: [{ pd: null, patch: 'Face_31' }],
    pickCell() {}, cellCenter: () => [0, 0, 0], cellNormal: () => [0, 0, 1], ringPd() {}, spherePd() {},
    worldR: () => 1, fmtR: (r) => r + ' mm', units: 'm', maxFlags: 6, spanF: 1, ignore: '.none', opts: {},
    hint() {}, onArm() {}, settle() {}, buildBefore: () => [], clickFree: () => true });
  const pick = () => window._vdbg.facepick.pickAt({ point: [0.01, 0.005, 0], normal: [0, 0, 1] });
  const faceChips = () => chips.items('chat').filter((i) => i.kind === 'face');
  const rows = () => window._vdbg[job + ':changes'].items().length;
  const out = {};
  out.first = await pick();
  out.chip = faceChips().map((i) => i.value);
  out.rowsAfterPick = rows();
  chips.remove('chat', faceChips()[0].key);                       // the chip's ✕
  out.rowsAfterX = rows();
  out.again = await pick();
  chips.clear('chat', { keys: faceChips().map((i) => i.key) });   // a chat send takes the chip
  out.rowsAfterSend = rows(); out.chipsAfterSend = faceChips().length;
  out.third = await pick();                                       // asked about again: its chip comes back
  out.rowsAfterThird = rows(); out.chipsAfterThird = faceChips().length;
  out.fourth = await pick();                                      // a click on a face with its chip: dropped
  out.rowsAfterFourth = rows(); out.chipsAfterFourth = faceChips().length;
  window.fetch = real;
  box.remove();
  return out;
})()"""


def test_a_face_picked_on_the_delivered_mesh_is_the_chat_chip_too(live):
    got = live.evaluate(HARNESS)
    assert got["first"] == {"picked": "Face_31"}, got
    assert got["chip"] == [{"id": "Face_31", "label": "Face 31 · flat 40 × 25 mm"}], got
    assert got["rowsAfterPick"] == 1 and got["rowsAfterX"] == 0, got
    assert got["again"] == {"picked": "Face_31"} and got["rowsAfterSend"] == 1 and got["chipsAfterSend"] == 0, got
    assert got["third"] == {"picked": "Face_31"} and got["rowsAfterThird"] == 1 and got["chipsAfterThird"] == 1, got
    assert got["fourth"] == {"dropped": "Face_31"} and got["rowsAfterFourth"] == 0 and got["chipsAfterFourth"] == 0, got


ADOPT = """(async () => {
  const { loadVtk } = await import('/static/js/viewer/scene/vtk_load.js');
  await loadVtk();
  const ch = await import('/static/js/viewer/changes.js');
  const dz = await import('/static/js/viewer/dispute.js');
  const job = 'T2';
  const box = document.createElement('div'); box.id = 'viewer-' + job;
  box.innerHTML = '<div class="rp-head"></div>' + ch.changesHtml(job); document.body.appendChild(box);
  const host = document.createElement('div'); box.appendChild(host);
  const b64 = (arr) => btoa(String.fromCharCode(...new Uint8Array(arr.buffer)));
  const face = { id: 'Face_31', label: 'Face 31 · flat 40 × 25 mm',
                 highlight: { points_b64: b64(new Float32Array([0, 0, 0, 0.04, 0, 0, 0, 0.025, 0])),
                              tris_b64: b64(new Uint32Array([0, 1, 2])), units: 'm' } };
  const real = window.fetch;
  window.fetch = async (url, init) => String(url).includes('/faces/at')
    ? new Response(JSON.stringify(face), { status: 200, headers: { 'content-type': 'application/json' } })
    : real(url, init);
  const reruns = [];
  dz.configureDispute({ onRerun: (...a) => reruns.push(a) });
  ch.bindChanges({ job, box, host, ren: { addActor() {}, removeActor() {}, getActors: () => [] }, rw: { render() {} },
    cam: {}, overlay: { anchor: () => () => {}, each() {} }, entries: [{ pd: null, patch: 'Face_31' }],
    pickCell() {}, cellCenter: () => [0, 0, 0], cellNormal: () => [0, 0, 1], ringPd() {}, spherePd() {},
    worldR: () => 1, fmtR: (r) => r + ' mm', units: 'm', maxFlags: 6, spanF: 1, ignore: '.none', opts: {},
    hint() {}, onArm() {}, settle() {}, buildBefore: () => [], clickFree: () => true });
  await window._vdbg.facepick.pickAt({ point: [0.01, 0.005, 0], normal: [0, 0, 1] });
  dz.adoptChange(job, 'N1', { faces: ['Face_31'], sessionId: 'S1' });
  const out = { reruns, from: dz.revisionOf('N1'), marks: dz.revisionMarks('N1').map((m) => [m.n, m.label]),
    busy: window._vdbg[job + ':changes'].busy(), pill: !!host.querySelector('.v-changing-pill'),
    current: !!box.querySelector('.rp-current-h'), changing: box.classList.contains('v-changing') };
  dz.revisionEnded('N1');
  out.freeAfter = !window._vdbg[job + ':changes'].busy() && !host.querySelector('.v-changing-pill');
  dz.adoptChange('GONE', 'N2', {});                               // the mesh no longer on screen: still a change run
  out.gone = [dz.revisionOf('N2'), reruns.length];
  window.fetch = real;
  box.remove();
  return out;
})()"""


def test_a_change_asked_in_the_chat_runs_as_one_sent_from_the_changes_box(live):
    got = live.evaluate(ADOPT)
    assert got["reruns"][0] == ["N1", "", "T2", "S1"] and got["from"] == "T2", got
    assert got["marks"] == [[1, "Flat 40 × 25 mm face"]], got
    assert got["busy"] and got["pill"] and got["current"] and got["changing"], got
    assert got["freeAfter"] and got["gone"] == ["GONE", 2], got
