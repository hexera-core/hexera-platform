# Responsibility: Verify the study and version screens (package 08) on the real workspace seam (B1's registry, the
# chat's own card drawing and mock_push) on ?mock=1: both packages load and register their card kinds, windows and
# panel, and the two-round study played through mock_push lands in the chat in time order with its counts.
# Boundaries: the shipped page, the shipped mock layer, the shipped seam. Skipped, saying so, until the B1 seam has been
# merged into this branch (`git merge integ-workspace`).
from __future__ import annotations

import pytest
from conftest import REPO

pytestmark = pytest.mark.ui

SEAM = REPO / "ui" / "js" / "workspace" / "registry.js"
need_seam = pytest.mark.skipif(not SEAM.exists(), reason="the B1 seam (ui/js/workspace/registry.js) is not merged here yet")


@need_seam
def test_both_packages_load_and_register_on_the_seam(page, base_url):
    from test_ws_frame_seam import _mock
    _mock(page, base_url)
    page.wait_for("globalThis.__hexeraWorkspacePackages", what="the workspace packages")
    got = page.evaluate("""(async () => {
      const loaded = await globalThis.__hexeraWorkspacePackages;
      const reg = await import('/static/js/workspace/registry.js');
      return { loaded, kinds: reg.cardKinds(), windows: reg.windows().map(w => w.id),
               icon: (reg.windowSpec('versions') || {}).icon ? 'svg' : null,
               panels: reg.sidePanels().length,
               css: ['ws_studies', 'ws_versions'].map(n => !!document.querySelector(`link[href$="/${n}.css"]`)) };
    })()""")
    assert "studies" in got["loaded"] and "versions" in got["loaded"], got
    assert {"study", "version", "family"} <= set(got["kinds"]), got
    assert {"study", "versions"} <= set(got["windows"]) and got["icon"] == "svg", got
    assert got["panels"] >= 1 and got["css"] == [True, True], got


@need_seam
def test_a_two_round_study_through_mock_push_lands_in_time_order(page, base_url):
    from test_ws_frame_seam import _mock, _session
    _mock(page, base_url)
    _session(page)
    page.wait_for("globalThis.__hexeraWorkspacePackages", what="the workspace packages")
    got = page.evaluate("""(async () => {
      await globalThis.__hexeraWorkspacePackages;
      const { play } = await import('/static/js/api/mock_push.js');
      const { twoRoundStudy } = await import('/static/js/workspace/studies/mock_events.js');
      const cc = document.getElementById('cc');
      const before = cc.children.length;
      // the study's card as the chat holds it once Proceed was pressed in the slot above the box: the approved record
      const ev = twoRoundStudy();
      ev[0] = { ...ev[0], card: { ...ev[0].card, state: 'approved', buttons: [] } };
      await play(ev, { gapMs: 5 });
      await new Promise(r => setTimeout(r, 300));
      const mine = [...cc.children].slice(before).map(el => {
        if (el.classList.contains('lc-record') && !el.classList.contains('lc-gone')) return 'start';
        const c = el.querySelector('.sv-card');
        if (!c) return null;
        if (c.classList.contains('ws-swarm-card')) return 'round ' + c.dataset.round;
        if (c.classList.contains('ws-end-card')) return 'end';
        return null;
      }).filter(Boolean);
      const head = n => document.querySelector(`.ws-swarm-card[data-round="${n}"] .sv-card-t`).textContent;
      return { mine, h1: head(1), h2: head(2),
               foot: document.querySelector('.ws-swarm-card[data-round="2"] .ws-sw-foot').textContent };
    })()""")
    assert got["mine"] == ["start", "round 1", "round 2", "end"], got
    assert got["h1"].endswith("round 1 · 4 workers") and got["h2"].endswith("round 2 · 3 workers"), got
    assert got["foot"] == "Best #14 · 7 of 8 builds used", got
