# Responsibility: Verify the end of a delivered run reads lean in the chat (owner, 14 Dec: "so much text so much flutter
#                 clutter ... cut it down immensely"): the run box folds to its header and a row of pictures, and the
#                 closing message is a headline, a few plain lines and one Details - each thing said once, none lost.
#                 A failed run keeps its reason and its way forward in full.
# Boundaries: the console's own modules in a real browser, fed through the one event dispatch; no network. With
#             LEAN_SHOT_DIR set, a 1440x900 picture of the chat column is saved as LEAN_SHOT_NAME (default after.png).
from __future__ import annotations

import base64
import json
import os
import re

import pytest
from test_run_one_format import ROUTES

pytestmark = pytest.mark.ui

THIN = ('Thin walls: 6 walls are under 2 elements through (thinnest 0.4 mm, about 0.86 elements through, at Face_7). '
        'Say "2 elements through the thin walls" to refine them.')
NOT_CONFIRMED = ("From your notes: You asked for finer elements at the face you picked (Face {n}): elements there are "
                 "about {mm} mm; the size the last mesh had there could not be measured, so the change is not confirmed.")
ALREADY = ("From your notes: You asked for finer elements at Face {n}: the mesh there is already about {mm} mm, finer "
           "than half of the part's 1.2 mm, so it keeps that size. Give a size if you want it finer still.")

#: the adafruit change run's closing message (our own message text, final_result.render_message's shape): a limit past
#: its mark with its detail, the standing closing, the facts, and the notes lines - the same mark said three times and
#: the same hint said three times (the backend's repeat is fixed elsewhere; the renderer says each thing once anyway)
ADAFRUIT = "\n".join([
    "Past a limit:",
    f"  - {THIN}",
    "    Measured on the built mesh: Face_7, Face_9, Face_12, Face_15, Face_21 and Face_30.",
    "The mesh is valid: no broken or inverted elements. The figures above are past the limits we aim for: weigh them "
    "before you rely on the results, or tell me what to change for a new run.",
    "Mesh generation completed successfully.",
    "Engine: Tetrahedral mesh (10-node tetrahedra)",
    "Size: 295,325 elements, built on the standard machine.",
    "Your part: 12 x 11 x 5.93 mm; the mesh: 12 x 11 x 5.93 mm.",
    "The AI reviewer left 2 notes for you to weigh; they are in the panel beside the mesh. Reviewer notes do not "
    "decide the result.",
    "Verdict: passed, with notes",
    NOT_CONFIRMED.format(n=12, mm="0.35"),
    NOT_CONFIRMED.format(n=12, mm="0.35"),
    NOT_CONFIRMED.format(n=12, mm="0.35"),
    NOT_CONFIRMED.format(n=31, mm="0.4"),
    "From your notes: You asked for finer elements at the face you picked (Face 4): the last mesh had about 0.6 mm "
    "there; this one has about 0.3 mm.",
    ALREADY.format(n=18, mm="0.3-0.5"),
    ALREADY.format(n=18, mm="0.3-0.5"),
    ALREADY.format(n=22, mm="0.45"),
    "From your notes: you asked for about 300k elements; planned about 289k, built 295,325.",
    "From your notes: Of the 2 things you asked for: 1 met, 1 met differently.",
    "From your notes: meshed with 10-node tetrahedra, as you asked.",
])

FAILED = """Mesh generation did not complete successfully.
The part has 2 bodies that touch but do not share faces, so the solid mesh would split at the contact. Merge them in your CAD, or tell me to treat them as separate parts, and run it again.
No downloadable mesh deliverable is available.
What each attempt did:
  - Attempt 1 (Gmsh): the volume mesh failed at the contact between the two bodies.
  - Attempt 2 (Netgen): the volume mesh failed at the contact between the two bodies."""

#: what the summary reads in view: every line of it, the Details' contents apart
READ = """
  const lines = (root) => [...root.querySelectorAll('p, li, dt, dd')].filter((e) => !e.querySelector('p, li'))
    .map((e) => e.textContent.replace(/[\\s\\u00a0]+/g, ' ').trim()).filter(Boolean);
  const read = (oc) => { const d = oc.querySelector('details');
    const shown = lines(oc).filter((t, i) => !d || ![...d.querySelectorAll('p, li, dt, dd')].some((e) =>
      e.textContent.replace(/[\\s\\u00a0]+/g, ' ').trim() === t));
    return { head: [...oc.querySelectorAll('.oc-head')].map((e) => e.textContent), shown,
             look: [...oc.querySelectorAll(':scope > .oc-look li')].map((e) => e.textContent.replace(/\\u00a0/g, ' ')),
             details: d ? lines(d) : [], toggles: oc.querySelectorAll('details').length,
             summary: d ? d.querySelector('summary').textContent : '', all: oc.textContent.replace(/\\u00a0/g, ' ') }; };
"""


def _outcome(live, text, opts):
    return live.evaluate("""(async () => {
      const { outcomeHtml } = await import('/static/js/render/outcome.js');""" + READ + """
      const host = document.createElement('div'); host.innerHTML = outcomeHtml(__TEXT__, __OPTS__);
      document.body.appendChild(host); const out = read(host.querySelector('.oc')); host.remove(); return out;
    })()""".replace("__TEXT__", json.dumps(text)).replace("__OPTS__", json.dumps(opts)))


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)*", text))


def test_the_adafruit_closing_reads_lean_and_loses_no_number(live):
    out = _outcome(live, ADAFRUIT, {"notes": True, "change": True})
    # one headline: the verdict and the count, in the engine's own element words
    assert out["head"] == ["Mesh ready, with notes: 295,325 quadratic tets."], out["head"]
    # at most six lines in view before Details (the "Needs a look" heading apart), and one Details toggle
    content = [t for t in out["shown"] if t != "Needs a look"]
    assert len(content) <= 6, content
    assert out["toggles"] == 1 and out["summary"] == "Details"
    # the limit past its mark on ONE line, with the user's next step
    assert out["look"] == [THIN], out["look"]
    # the picked places in one line, pointing at the panel that lists them
    assert ("Your 5 changes: 1 made, 2 not confirmed, 2 already finer - see Your change on the right. "
            "Give a size if you want it finer still.") in out["shown"], out["shown"]
    assert "Of the 2 things you asked for: 1 met, 1 met differently." in out["shown"]
    # never said twice, anywhere - summary or Details
    every = out["shown"] + out["details"]
    assert len(every) == len(set(every)), [t for t in every if every.count(t) > 1]
    assert out["all"].count("Give a size if you want it finer still") == 1
    assert out["all"].count("could not be measured") == 1 and "so the change is not confirmed" not in out["all"]
    assert out["all"].count("Face 12") == 1, out["details"]
    assert "From your notes" not in out["all"]
    assert "completed successfully" not in out["all"]
    # every number the message said is still in it, in view or under Details
    missing = _numbers(ADAFRUIT) - _numbers(out["all"])
    assert not missing, (sorted(missing), out["all"])


def test_details_hold_the_rest_once(live):
    out = _outcome(live, ADAFRUIT, {"notes": True, "change": True})
    d = " | ".join(out["details"])
    # the facts, the standing words and the row's own detail, each once
    for said in ("Measured on the built mesh: Face_7", "The mesh is valid: no broken or inverted elements.",
                 "Built on the standard machine.", "Part and mesh: 12 x 11 x 5.93 mm, the same.",
                 "Engine", "Tetrahedral mesh (10-node tetrahedra)", "Face 31", "0.6 → 0.3 mm"):
        assert said.replace("x", "×") in d or said in d, (said, out["details"])
    # the verdict the headline already says is not said again under it
    assert "passed, with notes" not in d


def test_a_first_mesh_says_its_places_without_the_change_panel(live):
    out = _outcome(live, ADAFRUIT, {"notes": True})
    assert any(t.startswith("Finer at 5 places: 1 made, 2 not confirmed, 2 already finer.") for t in out["shown"]), \
        out["shown"]
    assert "Your change" not in out["all"]


def test_a_mesh_with_nothing_to_look_at_is_one_headline_and_details(live):
    text = ("Mesh generation completed successfully.\nEngine: Tetrahedral mesh (10-node tetrahedra)\n"
            "Size: 48,120 elements, built on the standard machine.\nReview: passed")
    out = _outcome(live, text, {})
    assert out["head"] == ["Mesh ready: 48,120 quadratic tets."]
    assert out["shown"] == out["head"], out["shown"]
    assert out["details"] == ["Built on the standard machine.", "Engine", "Tetrahedral mesh (10-node tetrahedra)"]


def test_a_failed_run_keeps_its_reason_and_way_forward_in_full(live):
    out = live.evaluate("""(async () => {
      const { Stage } = await import('/static/js/render/stage.js');""" + READ + """
      Stage.mount(); Stage.ensureProc();
      Stage.final({pass:false, attempts:2, text: __TEXT__});
      const p = document.querySelector('.proc'), oc = document.querySelector('#cc .im.assistant .oc');
      return { ...read(oc), folded: p.classList.contains('proc-fold'),
               stepsShown: getComputedStyle(p.querySelector('.tl')).display !== 'none' };
    })()""".replace("__TEXT__", json.dumps(FAILED)))
    assert out["head"] == ["No mesh this time."]
    shown = " ".join(out["shown"])
    assert ("The part has 2 bodies that touch but do not share faces, so the solid mesh would split at the contact. "
            "Merge them in your CAD, or tell me to treat them as separate parts, and run it again.") in shown, shown
    assert "No downloadable mesh deliverable is available." in shown
    # where it stopped stays in view: a failed run's box is not folded
    assert not out["folded"] and out["stepsShown"]


BOX = """
  const { Stage } = await import('/static/js/render/stage.js');
  const { dispatch } = await import('/static/js/core/events.js');
  Stage.mount(); Stage.ensureProc();
  const T0 = Date.now() - 600000, iso = (t) => new Date(T0 + t * 1000).toISOString();
  Stage.clock(iso(0));
  let cur = null;
  const ev = (e) => { const {t, ...rest} = e; cur = dispatch({...rest, ts: iso(t)}, Stage, cur); };
  const seen = (el) => !!el && el.checkVisibility();
  const box = () => { const p = document.querySelector('.proc');
    return { shown: [...p.children].filter(seen).map((e) => e.className),
             title: p.querySelector('.proc-title').textContent, clock: p.querySelector('.proc-clock').textContent,
             pics: [...p.querySelectorAll('.e-shot')].filter(seen).length,
             steps: seen(p.querySelector('.tl')), expanded: p.querySelector('.proc-head').getAttribute('aria-expanded') }; };
"""


def test_the_finished_box_shows_its_header_and_pictures_until_opened(live):
    r = ROUTES["fea_gmsh"]
    out = live.evaluate("(async () => {" + BOX + "const events = " + json.dumps(r["mid"] + r["end"]) + """;
      events.forEach(ev);
      const running = box();
      Stage.final({pass: true, reviewOutcome: 'passed_with_notes', notes: [], createdAt: iso(0), endedAt: iso(431),
                   attempts: 1, text: __TEXT__});
      const done = box();
      document.querySelector('.proc .proc-head').click();
      const opened = box();
      document.querySelector('.proc .proc-head').click();
      return { running, done, opened, closed: box() };
    })()""".replace("__TEXT__", json.dumps(ADAFRUIT)), timeout=60)
    # while it runs the box is as it always was: its steps in view
    assert out["running"]["steps"], out["running"]
    # finished: the header and one row of pictures, nothing else
    d = out["done"]
    assert d["shown"] == ["proc-head", "proc-pics"], d
    assert d["title"] == "Mesh ready, with notes" and d["clock"], d
    assert d["pics"] == 1 and not d["steps"] and d["expanded"] == "false", d
    # the header opens the steps (the pictures stay, said once) and closes them again
    o = out["opened"]
    assert o["steps"] and o["pics"] == 1 and o["expanded"] == "true", o
    assert not out["closed"]["steps"]


def test_picture_of_the_chat_column(live):
    """The hand-back's picture: the adafruit-like run's end in the chat column, 1440x900 (LEAN_SHOT_DIR)."""
    folder = os.environ.get("LEAN_SHOT_DIR")
    if not folder:
        pytest.skip("LEAN_SHOT_DIR not set")
    live._send("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1,
                                                       "mobile": False})
    r = ROUTES["fea_gmsh"]
    box = BOX.replace("Stage.mount(); Stage.ensureProc();",
                      "Stage.mount(); Stage.chat('user', 'Make the 5 faces I picked finer, about 300k elements.');"
                      " Stage.ensureProc();")
    live.evaluate("(async () => {" + box + """
      const events = """ + json.dumps(r["mid"] + r["end"]) + """;
      events.forEach(ev);
      Stage.final({pass: true, reviewOutcome: 'passed_with_notes', notes: [], createdAt: iso(0), endedAt: iso(431),
                   attempts: 1, text: __TEXT__});
      await new Promise((res) => setTimeout(res, 600));
      document.querySelector('.proc').scrollIntoView({block: 'start'});
      return true;
    })()""".replace("__TEXT__", json.dumps(ADAFRUIT)), timeout=60)
    shot = live._send("Page.captureScreenshot", {"format": "png"})
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, os.environ.get("LEAN_SHOT_NAME", "after.png")), "wb") as fh:
        fh.write(base64.b64decode(shot["data"]))
