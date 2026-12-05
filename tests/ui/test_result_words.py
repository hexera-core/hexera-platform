# Responsibility: Verify the words a finished run says on screen (WORD-tmp rows): a typed ask the mesh missed is never
# said as a pass - the result screen, the run box, the review row and the chat's headline say one count in one wording.
# Boundaries: the console's own modules in a real browser; only pure functions, no network.
from __future__ import annotations

import pytest

pytestmark = pytest.mark.ui


def test_a_typed_ask_missed_reads_the_same_everywhere_and_never_as_a_pass(live):
    out = live.evaluate("""(async () => {
      const O = await import('/static/js/render/outcome.js');
      const { verdictOf } = await import('/static/js/viewer/result_panel.js');
      const { reviewEnd, reviewMark } = await import('/static/js/render/review_row.js');
      const { createRunProgress } = await import('/static/js/render/run_progress.js');
      const asks = {missed: 1, total: 3};
      const data = {pass: true, reviewOutcome: 'asks_not_met', asks, concerns: [], notes: [], findings: []};
      const end = reviewEnd(data, {checks: {bad: []}});
      let t = 0; const m = createRunProgress(() => t);
      m.final({pass: true, asks, totalMs: 540000}, 0);
      const head = (html) => { const d = document.createElement('div'); d.innerHTML = html;
                               return d.querySelector('.oc-head').textContent; };
      return {
        words: [O.asksWords(asks), O.asksWords({missed: 2, total: 0}), O.asksWords({missed: 1, total: 1}),
                O.asksWords({missed: 0, total: 3}), O.asksWords(null)],
        panel: verdictOf({outcome: 'asks_not_met', asks, withNotes: []}),
        panelOld: verdictOf({outcome: 'asks_not_met', asks: null}),
        notes: verdictOf({outcome: 'passed_with_notes', withNotes: ['x']}),
        review: end.verdict, mark: reviewMark(end, {checks: {bad: []}}),
        box: m.view().current,
        chat: head(O.outcomeHtml('Mesh generation completed successfully.', {asks, notes: false})),
      };
    })()""")
    said = "1 of the 3 things you asked for was not met"
    assert out["words"] == [said, "2 things you asked for were not met", "the one thing you asked for was not met", "", ""]
    assert out["panel"]["cls"] == "warn" and out["panel"]["head"] == f"Delivered, but {said}.", out["panel"]
    assert "Passed" not in out["panelOld"]["head"] and out["panelOld"]["cls"] == "warn", out["panelOld"]
    assert out["notes"]["head"] == "Passed with notes.", "our own limits past their mark stay a pass with notes"
    assert out["review"] == f"Delivered, but {said}." and out["mark"] == "warn"
    assert out["box"] == f"Mesh ready in 9 min, but {said}", out["box"]
    assert out["chat"] == f"Your mesh is ready, but {said}."
