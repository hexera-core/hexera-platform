# Responsibility: Verify the console asks the server for a repair review only when the server says
# the feature is on, and fetches its configuration once a page load rather than three times.
# Boundaries: the real page, the real app, a real browser - no stubbed fetch.
from __future__ import annotations

import pytest

import meshpipeline.settings.cad_repair as rcfg

pytestmark = pytest.mark.ui

# A REQUEST DESIGNED TO FAIL. CAD_REPAIR_REVIEW_ENABLED is false by default, so
# api/v1/repair_review.get_review answers 409 "Per-defect repair review is not enabled" for every
# run. Nothing told the page that, so it asked anyway and left
#   "Failed to load resource: the server responded with a status of 409 (Conflict)"
# in the browser console of a DELIVERED, PASSING mesh. Seen opening job 3e50f7df in the viewer on
# 2026-12-13. The page already fetches client-config; it now reads the flag from there first.

ASK = """(async () => {
  const cfg = await import('/static/js/shell/client_config.js');
  cfg._resetClientConfig();                       // this page has already fetched the document
  const review = await import('/static/js/review/review.js');
  const anchor = document.createElement('div');
  anchor.id = 'rv-test-anchor';
  document.body.appendChild(anchor);
  await review.offerReview('00000000-0000-4000-8000-00000000beef', anchor);
  await review.openParked('00000000-0000-4000-8000-00000000beef', anchor);
  return true;
})()"""


def _review_calls(page) -> list[str]:
    return [u for u in page.requests if "/review" in u and "/static/" not in u]


def test_a_deployment_with_review_off_is_never_asked_for_one(live, monkeypatch):
    monkeypatch.setattr(rcfg, "CAD_REPAIR_REVIEW_ENABLED", False)
    assert live.evaluate(ASK) is True
    live.settle()
    assert _review_calls(live) == [], (
        "the page asked for a repair review the server has switched off; every one of these is a "
        f"409 in the user's console: {_review_calls(live)}")


def test_a_deployment_with_review_on_is_still_asked(live, monkeypatch):
    """THE CONTROL. The point is to stop a request that cannot succeed, not to stop the feature:
    with it switched on the page must still ask, or this 'fix' would have hidden a live review."""
    monkeypatch.setattr(rcfg, "CAD_REPAIR_REVIEW_ENABLED", True)
    assert live.evaluate(ASK) is True
    live.settle()
    assert _review_calls(live), (
        "the page did not ask for a repair review on a deployment that offers one - the config "
        "check is now hiding the feature instead of skipping a doomed request")


def test_concurrent_callers_share_one_fetch_of_the_configuration(live):
    """THREE FETCHES FOR ONE DOCUMENT. shell/intake_formats.js cached the answer but had no
    in-flight guard, and shell/composer.js asks it twice (line 96 on the way in, line 456 for the
    picker), so two requests raced out before either could populate that cache; viewer/viewer.js
    then fetched the same document a third time for its own policy block. shell/client_config.js
    caches the PROMISE, so a caller that arrives while a request is open joins it.

    THE RACE IS THE TEST. Asserting one fetch on a plain page load proves nothing - a page with no
    job open fetches once whatever the code does. These are the three callers the page itself has,
    started together.

    WHAT IT DOES NOT PROVE. It cannot reproduce the state before the fix: the old `intake_formats`
    held a private `_cache` with no reset seam, so by the time a test could run it was already warm
    from the page's own load and answered without a fetch. Checked by deleting the `_inFlight`
    guard from `client_config.js` and running this: it fails with 3 requests, the same three the
    page used to make. It guards the shared promise from here on; it is not a reproduction of the
    bug that prompted it."""
    live.settle()
    before = len([u for u in live.requests if "/api/v1/client-config" in u])
    assert live.evaluate("""(async () => {
      const cfg = await import('/static/js/shell/client_config.js');
      cfg._resetClientConfig();
      const intake = await import('/static/js/shell/intake_formats.js');
      await Promise.all([intake.loadIntakeFormats(),   // composer, on the way in
                         intake.loadIntakeFormats(),   // composer again, for the picker
                         cfg.loadClientConfig()]);     // the viewer's policy block
      return true;
    })()""") is True
    live.settle()
    after = len([u for u in live.requests if "/api/v1/client-config" in u])
    assert after - before == 1, (
        f"three callers started together put {after - before} requests for one document on the "
        "wire; the in-flight promise is not being shared")


def test_a_configuration_that_could_not_be_read_does_not_hide_the_feature(live, monkeypatch):
    """GUESSING FALSE WOULD BE WORSE THAN THE 409. A page that cannot read the document must still
    ask, so a deployment that DOES offer review keeps offering it when one fetch fails; the 409 is
    the real gate and always was."""
    monkeypatch.setattr(rcfg, "CAD_REPAIR_REVIEW_ENABLED", True)
    assert live.evaluate("""(async () => {
      const cfg = await import('/static/js/shell/client_config.js');
      cfg._resetClientConfig();
      const real = window.fetch;
      window.fetch = (u, o) => String(u).includes('/client-config')
        ? Promise.reject(new TypeError('offline'))      // the document cannot be read
        : real(u, o);
      try { return await cfg.reviewEnabled(); } finally { window.fetch = real; }
    })()""") is True, "a page that could not read the configuration decided the feature was off"
