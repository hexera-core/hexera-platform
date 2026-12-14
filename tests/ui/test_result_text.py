# Responsibility: Verify a finished run's closing message reads as a summary and loses no word on the way.
from __future__ import annotations

import json
import re

import pytest

pytestmark = pytest.mark.ui

#: The shapes final_result.render_message writes, one per ending.
CONCERNS = """Delivered with the reviewer's concerns:
  - IMPORTANT - Cells degrade where the mesh steps from coarse to fine
    Reviewer: The wall patch shows connected cut-cell fields. Nevertheless, maximum face non-orthogonality is 71.0953 degrees, above the 65 degree advisory tolerance; this is a material CFD mesh-quality concern.
    (the review asked for a rebuild for this; the rebuild could not satisfy it)
Every validity check on the mesh passed - it is sound and every boundary you named is there with the right type - so it is delivered. The reviewer's points above are listed for you to weigh; look at those areas before you rely on the results, or tell me what to change for a new run.
Mesh generation completed successfully.
Engine: cfmesh
Mesh detail preference: Standard (user requested)
Required deliverable: ready to download
Review: delivered with concerns (see above)"""

PASSED = """Mesh generation completed successfully.
Engine: snappy
Mesh detail preference: Standard (system default)
Required deliverable: ready to download
Reviewer notes (an AI reviewer looked at the mesh; its notes are for you to weigh and do not decide the result):
  - Reviewer note: Wall layers: 4.71 of 5 layers on average over 97.3412% of the wall.
Review: passed"""

FAILED = """Mesh generation did not complete successfully.
The part has 2 bodies that touch but do not share faces, so the solid mesh would split at the contact. Merge them in your CAD, or tell me to treat them as separate parts, and run it again.
No downloadable mesh deliverable is available.
What each attempt did:
  - Attempt 1 (Gmsh): the volume mesh failed at the contact between the two bodies.
  - Attempt 2 (Netgen): the volume mesh failed at the contact between the two bodies."""


#: NOTE-spec32 - dev, 12 Dec (madeup_ch_small.step, "hex mesh, 4 mm"): two told lines for one part
TOLD = ("Part_1: swept hex mesh (1,992 hexahedra, 48 wedges; 98% hexahedra). The hexahedra are stacked along Z. The 48 "
        "wedges are in the 4 corner columns where two slanted faces meet: an element edge follows the line between the "
        "two faces, so no element is folded across it.",
        "Part_1: 4 chamfers are smaller than one element at this size, so each is a single line of nodes on the "
        "chamfer, not a row of elements. A finer size gives them a row of their own.")
MODEL = f"""Mesh generation completed successfully.
Your part: 100 x 60 x 24 mm; the mesh: 100 x 60 x 24 mm.
From your model: {TOLD[0]} {TOLD[1]}
From your notes: Of the 2 things you asked for: 2 met.
Engine: Swept hex mesh (hexahedra)
Review: passed"""


def _render(live, text: str, concerns: bool = False) -> dict:
    return live.evaluate("""(async () => {
      const { outcomeHtml } = await import('/static/js/render/outcome.js');
      const host = document.createElement('div');
      host.innerHTML = outcomeHtml(__TEXT__, {concerns: __CONCERNS__});
      document.body.appendChild(host);
      // every text node on its own, so a label and its value never run together
      const text = () => { const w = document.createTreeWalker(host, NodeFilter.SHOW_TEXT);
        const parts = []; while (w.nextNode()) parts.push(w.currentNode.nodeValue); return parts.join(' '); };
      const all = text();
      host.querySelectorAll('details').forEach(d => d.remove());
      const shown = text();
      const q = (s) => [...host.querySelectorAll(s)].map(e => e.textContent.trim());
      host.remove();
      return {all, shown, head: q('.oc-head'), rows: q('.oc-row .oc-txt'),
              tags: q('.oc-tag'), facts: q('.oc-fact dt'), titles: q('.oc-h')};
    })()""".replace("__TEXT__", json.dumps(text)).replace("__CONCERNS__", json.dumps(concerns)))


def _words(text: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[A-Za-z]{4,}", text)}


@pytest.mark.parametrize("text,concerns", [(CONCERNS, True), (PASSED, False), (FAILED, False)],
                         ids=["concerns", "passed", "failed"])
def test_no_word_of_the_message_is_lost(live, text, concerns):
    out = _render(live, text, concerns)
    # the outcome line itself becomes the headline; "(see above)" points at what is now beside it;
    # two fact labels and the "Reviewer note" prefix are said in plain words / by their heading; a verdict the
    # headline says ("Review: delivered with concerns") is said once, by the headline
    dropped = {"generation", "completed", "successfully", "complete", "above",
               "preference", "required", "deliverable", "note", "review", "delivered", "concerns",
               "passed", "important"}
    missing = _words(text) - _words(out["all"]) - dropped
    assert not missing, f"words the summary dropped: {sorted(missing)}"


def test_a_delivered_mesh_with_concerns_reads_as_a_headline_a_row_and_one_details(live):
    out = _render(live, CONCERNS, concerns=True)
    assert out["head"] == ["Mesh ready, with concerns."]
    # the concern on one line under "Needs a look"; no badge, no per-row fold
    assert out["titles"] == ["Needs a look"]
    assert out["rows"] == ["Cells degrade where the mesh steps from coarse to fine"]
    assert out["tags"] == []
    # the facts, the reviewer's long finding and the standing closing are under the one Details
    for fact in ("Engine", "Detail level", "Download"):
        assert fact in out["all"] and fact not in out["shown"], fact
    assert "Nevertheless" not in out["shown"] and "Nevertheless" in out["all"]
    assert "71.1" not in out["shown"] and "71.0953" in out["all"]
    assert "  - " not in out["all"] and "IMPORTANT -" not in out["all"]
    # every paragraph is said once, whole, under Details - never its lead in view and again below (C-13)
    lead = "Every validity check on the mesh passed - it is sound"
    assert out["all"].count(lead) == 1 and lead not in out["shown"], out["all"]
    assert "The reviewer's points above are listed for you to weigh" in out["all"]


def test_a_passed_mesh_is_its_headline_with_the_reviewers_notes_under_details(live):
    out = _render(live, PASSED)
    assert out["head"] == ["Mesh ready."]
    assert out["titles"] == [] and out["rows"] == []
    assert "Wall layers: 4.71 of 5 layers on average over 97.3412% of the wall." in out["all"]
    assert "Wall layers" not in out["shown"]


def test_a_failed_run_keeps_its_reason_and_its_way_forward_on_the_summary(live):
    out = _render(live, FAILED)
    assert out["head"] == ["No mesh this time."]
    assert "Merge them in your CAD" in out["shown"], "the way forward was folded away"
    assert out["titles"] == ["What each attempt did"]
    assert len(out["rows"]) == 2


def test_every_line_told_from_the_model_is_on_the_summary_whole(live):
    # the summary cut the paragraph to its first sentence: the second told line and why there are 48 wedges were only
    # under Details, folded away
    out = _render(live, MODEL)
    for told in TOLD:
        assert told in out["shown"], (told, out["shown"])
        assert out["all"].count(told) == 1, out["all"]


def test_a_one_line_ending_stays_a_plain_chat_line(live):
    out = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');
      Stage.mount(); Stage.ensureProc();
      Stage.final({pass:false, attempts:1, text:'it failed'});
      return [...document.querySelectorAll('#cc .im.assistant .txt')].map(t => t.innerHTML);
    })()""")
    assert out == ["it failed"], out
