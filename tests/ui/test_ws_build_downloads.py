# Responsibility: Verify a build shows Download (and its Report) only once it has delivered: one still building, or one
#                 not delivered, has none in its viewer's panel; one that ends while another build is shown has them
#                 when it is shown again (fam-builds-load, 19 Dec: a building build showed Download).
# Boundaries: the shipped page on ?mock=1 (the shipped mock layer); a build's end is the mock's record changed plus the
#             worker push the server sends when a build ends.
from __future__ import annotations

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui

# what build #n's viewer panel offers to download (null: no viewer of it)
PANEL = """(n) => { const v = document.getElementById('viewer-mockjob-' + n);
  if (!v) return null;
  return {dl: !!v.querySelector('.rp-dltrig, .rp-dlmenu'), report: !!v.querySelector('.rp-signoff, .rp-report'),
          shown: !v.hidden,
          words: [...v.querySelectorAll('button, a')].map((b) => b.textContent.trim())
            .filter((t) => /download|report|everything/i.test(t))}; }"""


def _mock(page, base_url):
    page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    page.wait_for("(async () => { const m = await import('/static/js/api/mock_workspace.js'); await m.ready; "
                  "return !!m.installed(); })()", timeout=30, what="the mock layer")
    page.wait_for("document.documentElement.dataset.wsDemo === 'ready'", timeout=90, what="the demo part")


def test_only_a_delivered_build_offers_download(page, base_url):
    _mock(page, base_url)
    got = page.evaluate(f"""(async () => {{
      const panel = {PANEL};
      await _wsdbg.showBuild(13); const building = panel(13);
      await _wsdbg.showBuild(4); const failed = panel(4);
      await _wsdbg.showBuild(14); const passed = panel(14);
      return {{building, failed, passed}};
    }})()""", timeout=120)
    assert got["building"] and got["building"]["shown"], got
    assert got["building"]["dl"] is False and got["building"]["report"] is False and got["building"]["words"] == [], got
    assert got["failed"]["dl"] is False and got["failed"]["words"] == [], got
    assert got["passed"]["dl"] is True and "Download" in " ".join(got["passed"]["words"]), got
    assert_clean(page, "builds shown while building, not delivered and delivered")


END = """(async (n) => {
      const b = __wsMock.builds.find((x) => x.number === n), b14 = __wsMock.builds.find((x) => x.number === 14);
      Object.assign(b, {status: 'passed', status_words: 'Passed', ended_at: new Date().toISOString(), seconds: 600,
                        facts: {...b14.facts}, steps: b14.steps, checks: b14.checks});
      const r = await import('/static/js/workspace/registry.js');
      r.emitPush({status: 'worker', study_id: b.study_id, worker: {build: n, state: 'done', status: 'passed'}});
    })(__N__)"""


def _end(page, n: int):
    """Build #n delivers: its record now says so, and the worker push the server sends when a build ends arrives."""
    page.evaluate(END.replace("__N__", str(n)))
    page.wait_for(f"(_wsdbg.state().builds || []).some((b) => b.number === {n} && b.status === 'passed')", timeout=30,
                  what=f"the workspace to read #{n} as delivered")


def test_a_build_that_ends_while_it_is_shown_offers_download_without_a_click(page, base_url):
    _mock(page, base_url)
    was = page.evaluate(f"(async () => {{ const panel = {PANEL}; await _wsdbg.showBuild(17); return panel(17); }})()",
                        timeout=120)
    assert was and was["shown"] and was["dl"] is False and was["words"] == [], was
    _end(page, 17)
    page.wait_for(f"(() => {{ const p = ({PANEL})(17); return !!(p && p.shown && p.dl); }})()", timeout=60,
                  what="#17's panel to offer Download once it delivered")
    now = page.evaluate(f"({PANEL})(17)")
    assert "Download" in " ".join(now["words"]), now
    assert_clean(page, "a build that delivered while shown")


def test_a_build_that_ends_while_another_is_shown_offers_download_when_shown_again(page, base_url):
    _mock(page, base_url)
    was = page.evaluate(f"""(async () => {{
      const panel = {PANEL};
      await _wsdbg.showBuild(15); const building = panel(15);
      await _wsdbg.showBuild(14);
      return building;
    }})()""", timeout=120)
    assert was["dl"] is False and was["words"] == [], was
    _end(page, 15)
    after = page.evaluate(f"""(async () => {{
      const panel = {PANEL};
      await _wsdbg.showBuild(15);
      return {{panel: panel(15), viewers: document.querySelectorAll('[id="viewer-mockjob-15"]').length}};
    }})()""", timeout=120)
    assert after["viewers"] == 1 and after["panel"]["shown"] and after["panel"]["dl"] is True, after
    assert "Download" in " ".join(after["panel"]["words"]), after
    assert_clean(page, "a build shown again after it delivered")
