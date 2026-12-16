# Responsibility: Verify a result card never asserts a delivery the same card will not make, and
#                 that a run whose mesh was built is not said to have stopped before building it.
# Boundaries: the console's own modules in the served page, in a real browser; no network.
from __future__ import annotations

import json

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

#: THE RECORD OF JOB 79e1a3e4, read off the live API after its re-delivery. The real Corintis
#: plate, driven end to end as a customer: 279.3M cells in 2 h 2 m 25 s, refused by the
#: `patch_contract` gate over `wall_outer` - the plate's own outer wall, a patch name of OUR
#: making - and then re-delivered from its own workspace in 418.6 s with no re-mesh. The row was
#: deliberately left `failed`, so every field below is what a customer's page is served:
#:
#:   status failed            - `pass` is false; no surface may claim it passed
#:   mesh_available true      - the server holds the mesh; /surface answers 86,904,121 bytes
#:   reviewer_verdict null    - no review was ever reached, so there is no verdict to show
#:   executor_success false,
#:   failed_gate patch_contract - the executor's own account says a VALIDITY gate failed
#:   three artifact rows      - delivery_manifest.customer_visible = 3, each with a signed link
#:
#: The message is `final_result.render_message` re-rendered from that record, word for word.
RECORD = {
    "id": "79e1a3e4-c6d2-4aa6-b6e5-bd9403126d4a",
    "status": "failed",
    "current_attempt": 1,
    "mesh_available": True,
    "reviewer_verdict": None,
    "final_result": {"executor_success": False, "failed_gate": "patch_contract"},
    "artifacts": [
        {"id": "f4728da5-1391-4444-a782-7ae1ebf8212f", "artifact_type": "repair_report",
         "label": "CAD inspection report (.json)", "size_bytes": 4239518,
         "download_url": "/d/repair_report"},
        {"id": "483e5991-9dc0-4aa2-af79-d62f36b0a245", "artifact_type": "mesh",
         "label": "Surface preview (.msh)", "size_bytes": 135431755, "download_url": "/d/mesh"},
        {"id": "be174b4f-bf40-45ed-bac9-31e84800dbfd", "artifact_type": "mesh_bundle",
         "label": "OpenFOAM case (conjugate: coolant + metal) (.tar.gz)",
         "size_bytes": 23109692670, "download_url": "/d/mesh_bundle"},
    ],
    "final_message": (
        "Mesh generation completed; the run did not.\n"
        "Your mesh was built and it is stored: the deliverables on this result are ready to "
        "download. The run is still recorded as failed, and this is what failed.\n"
        "The mesh has 'wall_outer', which you did not approve, so the mesh does not match what "
        "you approved. This is our mistake, not your geometry's.\n"
        "Nothing needs to be run again to get this mesh: it is already built and stored, and "
        "running the same request again would build the same mesh a second time.\n"
        "If you want a different mesh, tell me what to change in this chat and I will set up a "
        "new run.\n"
        "Required deliverable: ready to download\n"
        "Review: not reached, so this mesh has no verdict"),
}

#: WHAT THE SAME RUN SAID BEFORE THE RE-DELIVERY, and it was true then: no mesh row had been
#: written, so there was nothing to hand over and the page said so. This is the control - the fix
#: must not be "offer something whatever the record holds".
NOTHING_DELIVERED = {
    "id": "79e1a3e4-c6d2-4aa6-b6e5-bd9403126d4a",
    "status": "failed", "current_attempt": 1, "mesh_available": False,
    "reviewer_verdict": None,
    "final_result": {"executor_success": False, "failed_gate": "patch_contract"},
    "artifacts": [],
    "final_message": (
        "Mesh generation did not complete successfully.\n"
        "The mesh has 'wall_outer', which you did not approve, so the mesh does not match what "
        "you approved. This is our mistake, not your geometry's.\n"
        "No downloadable mesh deliverable is available.\n"
        "We did not try again: another attempt would hit the same problem."),
}

#: The result card as main.js builds it for a run that earned NO result surface: the closing
#: account in the chat voice (render/outcome.js), and the handover panel under it
#: (render/repair.js). Both read the same `data`, so what the card claims and what it offers are
#: produced here exactly as a customer is served them.
CARD = """
  const { terminalResult } = await import('/static/js/realtime/stream.js');
  const { resultSurface } = await import('/static/js/core/events.js');
  const { outcomeHtml } = await import('/static/js/render/outcome.js');
  const { openRepairPanel } = await import('/static/js/render/repair.js');
  const build = (job) => {
    const data = terminalResult(job, '');
    const surface = resultSurface(data);
    const anchor = document.createElement('div');
    document.body.appendChild(anchor);
    const said = document.createElement('div');
    said.innerHTML = outcomeHtml(data.text);
    anchor.appendChild(said);
    const panel = surface === 'none' ? openRepairPanel(job.id, anchor, data) : null;
    const offered = [...anchor.querySelectorAll('a[download]')].map((a) => ({
      artifactId: a.dataset.artifactId || '', label: a.textContent.trim().replace(/\\s+/g, ' '),
    }));
    const out = {
      surface, panel: !!panel, offered, text: anchor.textContent.replace(/\\s+/g, ' '),
      // the record's own rows, so coverage is measured against the delivery and not a literal
      delivered: (data.files || []).map((f) => ({ artifactId: f.id, type: f.type })),
      canvases: anchor.querySelectorAll('canvas').length,
    };
    anchor.remove();
    return out;
  };
"""


def test_a_result_card_offers_every_deliverable_its_own_message_says_is_ready(live):
    """THE REGRESSION. A page may not assert a delivery it will not make.

    After the re-delivery this card told the customer "Your mesh is ready, after a failure on our
    side", "the deliverables on this result are ready to download" and "Required deliverable:
    ready to download", and offered beside it ONE file: the 4.0 MB CAD inspection report. The
    86,904,121-byte surface, the 135.4 MB preview and the 23.1 GB solver case were all in the
    record with signed links, and all three were dropped, because the panel filtered the record
    down to the repair pair. Claiming a deliverable you do not hand over is worse than admitting
    there is none - before the re-delivery the same page said "No downloadable mesh deliverable is
    available", and that was honest.
    """
    got = live.evaluate("(async () => {" + CARD + """
      return build(__RECORD__);
    })()""".replace("__RECORD__", json.dumps(RECORD)), timeout=60)

    # THE ANTECEDENT, in the server's own words rather than the test's: this card does claim a
    # download is ready. If the backend ever stops saying so, this row has nothing to guard and
    # should fail loudly rather than pass vacuously.
    assert "ready to download" in got["text"], (
        "the record no longer claims a ready download, so this guard is testing nothing: "
        f"{got['text'][:400]}")

    # THE INVARIANT: every row the record delivered has a control on the same card.
    assert got["delivered"], "the fixture record delivered nothing"
    offered_ids = {o["artifactId"] for o in got["offered"]}
    missing = [d for d in got["delivered"] if d["artifactId"] not in offered_ids]
    assert not missing, (
        "the card says the deliverables are ready to download and does not offer "
        f"{len(missing)} of {len(got['delivered'])} of them: "
        + ", ".join(f"{d['type']} ({d['artifactId']})" for d in missing))


def test_the_mesh_it_hands_over_is_not_called_good(live):
    """The other half of the same honesty, and the reason the mesh is NOT shown as a result.

    This mesh's own report reads `ok: false` with five failing checkMesh checks per region, the
    executor refused it on `patch_contract`, and no reviewer ever saw it. So the card may hand the
    file over and must not dress it as a pass: no surface, no 3D view, and the panel says in plain
    words that nothing judged it.
    """
    got = live.evaluate("(async () => {" + CARD + """
      return build(__RECORD__);
    })()""".replace("__RECORD__", json.dumps(RECORD)), timeout=60)

    # IT STILL EARNS NO SURFACE. `patch_contract` really did fail, so "a mesh that cleared every
    # executor validity gate" would be a second false claim in place of the first.
    assert got["surface"] == "none", (
        "a run that failed a validity gate was promoted to a result surface it did not earn: "
        f"{got['surface']}")
    assert got["canvases"] == 0, "a run with no proved gate drew a 3D view of its mesh"
    assert "no verdict" in got["text"], (
        f"the card hands a mesh over without saying nothing judged it: {got['text'][:400]}")
    assert_clean(live, "the result card for a delivered mesh on a failed run")


def test_a_run_that_delivered_nothing_still_offers_nothing(live):
    """THE CONTROL, so the fix cannot be "offer something whatever the record holds".

    This is the same job before its re-delivery: no artifact rows, and a message that says so.
    Nothing is claimed and nothing is offered, which is what honest looks like with no mesh.
    """
    got = live.evaluate("(async () => {" + CARD + """
      return build(__RECORD__);
    })()""".replace("__RECORD__", json.dumps(NOTHING_DELIVERED)), timeout=60)

    assert got["delivered"] == [] and got["offered"] == [], (
        f"a run that delivered nothing offered {got['offered']}")
    assert got["panel"] is False, "an empty handover panel was drawn over a run with no files"
    assert "No downloadable mesh deliverable is available" in got["text"], got["text"][:400]


#: Job 79e1a3e4's lanes, event for event out of its own log. There is no `meshing` event in it:
#: the cfmesh_conjugate run spent its whole 2 h 6 m in the builder lane between "Designing the
#: mesh" (12:41:35Z) and "Mesh built" (14:47:35Z), and the engine never published one.
LANES = """
      ev({type:'stage', stage:'engine_select'});
      ev({type:'note', stage:'engine_select', tone:'info',
          text:'Mesh engine: Conjugate (coolant + metal) - the one you asked for'});
      ev({type:'attempt', stage:'builder', n:1, of:5});
      ev({type:'note', stage:'builder', tone:'info', text:'Designing the mesh'});
      ev({type:'note', stage:'builder', tone:'info', text:'Mesh built'});
      ev({type:'stage', stage:'executor'});
"""


def test_a_run_that_built_a_mesh_is_not_said_to_have_stopped_in_planning(live):
    """THE RUN CARD'S OWN LIE, measured on the same job.

    The headline read "Stopped while planning the mesh." over a step ticked at 126 min, while the
    panel below it was handing over a 279.3M-cell mesh. The builder lane covers designing the mesh
    AND building it, and only the engine's `meshing` event splits them; this engine sent none, so
    the plan step absorbed the entire build and `final` marked it failed. The page cannot know how
    that span divides and must not invent one - but it must not caption 126 min of meshing as
    planning either, and it must not claim the run stopped before the mesh it is handing over.
    """
    got = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      const { dispatch } = await import('/static/js/core/events.js');
      const { terminalResult } = await import('/static/js/realtime/stream.js');
      Stage.mount(); Stage.ensureProc();
      let cur = null;
      const ev = (e) => { cur = dispatch(e, Stage, cur); };
""" + LANES + """
      Stage.final(terminalResult(__RECORD__, ''));
      const g = document.querySelector('#run-progress .gp');
      return {
        now: g.querySelector('.gp-now').textContent,
        steps: [...g.querySelectorAll('.gp-step')].map((s) =>
          s.className.replace('gp-step ', '') + ':' + s.querySelector('.gp-label').textContent
          + '@' + s.querySelector('.gp-t').textContent),
      };
    })()""".replace("__RECORD__", json.dumps(RECORD)), timeout=60)

    assert "planning" not in got["now"].lower(), (
        f"the card blamed planning for a run that built and delivered a mesh: {got['now']}")
    assert got["now"] == "Stopped after the mesh was built.", got["now"]
    # ...and no step carries the build's time under a planning caption.
    planning = [s for s in got["steps"] if "lanning" in s]
    assert not planning, f"a step still captions the build as planning: {planning}"
    assert any(s.startswith("done:Built the mesh") for s in got["steps"]), got["steps"]
    assert_clean(live, "the run line for a run whose mesh was built")
#: THE SAME RECORD on a run whose engine DID publish its mesher event. cfmesh_conjugate publishes
#: none - the lanes above are job 79e1a3e4's own, and that is the whole reason its build sat in
#: the builder lane - so this is every other engine's shape, and it is what THIS job's shape
#: becomes the day the engine starts publishing one. Here the build has a step of its own and the
#: executor's quality check opens one of its own, which it then fails.
MESHER_LANES = """
      ev({type:'stage', stage:'engine_select'});
      ev({type:'note', stage:'engine_select', tone:'info',
          text:'Mesh engine: Conjugate (coolant + metal) - the one you asked for'});
      ev({type:'attempt', stage:'builder', n:1, of:5});
      ev({type:'note', stage:'builder', tone:'info', text:'Designing the mesh'});
      ev({type:'meshing', stage:'builder', engine:'cfmesh_conjugate', budget_s:20000});
      ev({type:'meshed', stage:'builder', cells:279286964});
      ev({type:'stage', stage:'executor'});
      ev({type:'note', stage:'executor', tone:'error', text:'The mesh did not pass its checks'});
"""


def test_a_delivered_mesh_does_not_erase_where_the_run_actually_stopped(live):
    """THE MIRROR OF THE ROW ABOVE, and the reason the step outranks the record.

    A delivered mesh row proves the run did not end WITHOUT a mesh. It does NOT prove the run
    stopped at the build: this run meshed, delivered the same three rows, and then its quality
    check refused the mesh - so it stopped THERE, two steps later. Saying "Stopped after the mesh
    was built." over a step ticked `failed:Checking quality` tells the customer less than the page
    has already measured and contradicts the step directly beneath it. The same page once blamed
    the quality check for a run that never meshed (job 82e77c58); this is that error with the
    terms swapped, and it is just as wrong.
    """
    got = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      const { dispatch } = await import('/static/js/core/events.js');
      const { terminalResult } = await import('/static/js/realtime/stream.js');
      Stage.mount(); Stage.ensureProc();
      let cur = null;
      const ev = (e) => { cur = dispatch(e, Stage, cur); };
""" + MESHER_LANES + """
      Stage.final(terminalResult(__RECORD__, ''));
      const g = document.querySelector('#run-progress .gp');
      return {
        now: g.querySelector('.gp-now').textContent,
        steps: [...g.querySelectorAll('.gp-step')].map((s) =>
          s.className.replace('gp-step ', '') + ':' + s.querySelector('.gp-label').textContent),
      };
    })()""".replace("__RECORD__", json.dumps(RECORD)), timeout=60)

    # the step that was blamed is still the one the run stopped in...
    assert any(s.startswith("failed:Checking quality") for s in got["steps"]), got["steps"]
    assert got["now"] == "Stopped while checking quality.", (
        "a delivered mesh row erased where the run actually stopped: "
        f"{got['now']} over {got['steps']}")
    # ...and the mesh it delivered is still ticked as built, on its own step this time.
    assert any(s.startswith("done:Meshed - 279,286,964 cells") for s in got["steps"]), got["steps"]
    assert_clean(live, "the run line for a mesh delivered before a later step failed")
#: THE DEGRADED READ. `mesh_available` is not a column - it is read out of the viewer payload, and
#: api/v1/simulation.py's `_viewer_data_or_empty` returns {} when that payload is absent or the
#: object store is briefly unreachable, "so status still renders". The artifact rows are listed
#: anyway, with their signed links. So a run the reviewer DID judge is served with mesh rows,
#: mesh_available false, and its verdict in the same payload - and `resultSurface` returns 'none',
#: which puts it in the handover panel rather than the viewer.
JUDGED_BUT_NO_SURFACE = {
    "id": "a0d71e63-0000-4000-8000-000000000001",
    "status": "failed", "current_attempt": 2,
    # the viewer payload could not be read on THIS request; the rows below are unaffected
    "mesh_available": False,
    "reviewer_verdict": "FAIL",
    "reviewer_reasoning": "The wall layers are missing over the coolant inlet.",
    "final_result": {"executor_success": True},
    "artifacts": [
        {"id": "483e5991-9dc0-4aa2-af79-d62f36b0a245", "artifact_type": "mesh",
         "label": "Surface preview (.msh)", "size_bytes": 135431755, "download_url": "/d/mesh"},
        {"id": "be174b4f-bf40-45ed-bac9-31e84800dbfd", "artifact_type": "mesh_bundle",
         "label": "OpenFOAM case (.tar.gz)", "size_bytes": 23109692670,
         "download_url": "/d/bundle"},
    ],
    "final_message": "The mesh was built. The review asked for changes.",
}


def test_the_handover_does_not_deny_a_review_the_record_recorded(live):
    """A panel that explains itself may not assert a history its own record refutes.

    The mesh group says why the file is not shown as a result. On job 79e1a3e4 that reason is
    true - no review was ever reached. It is NOT true of every run that lands here: the record
    above carries `reviewer_verdict: FAIL`, and only a degraded viewer-payload read put it in
    this panel instead of the viewer. Telling that customer "no review was reached" would be
    refuted by the very payload the sentence was rendered from.
    """
    got = live.evaluate("(async () => {" + CARD + """
      return build(__RECORD__);
    })()""".replace("__RECORD__", json.dumps(JUDGED_BUT_NO_SURFACE)), timeout=60)

    # it is still here rather than in the viewer, and it still hands the mesh over
    assert got["surface"] == "none" and got["panel"] is True, got["surface"]
    assert len(got["offered"]) == 2, got["offered"]
    assert "no review was reached" not in got["text"], (
        "the panel told a customer no review was reached over a record whose verdict is FAIL: "
        f"{got['text'][:400]}")
    # ...and it still refuses to call the mesh good
    assert "Nothing here says it is good" in got["text"], got["text"][:400]
    assert got["canvases"] == 0, "a run with no proved gate drew a 3D view of its mesh"
    assert_clean(live, "the handover panel for a judged run with no readable viewer payload")
