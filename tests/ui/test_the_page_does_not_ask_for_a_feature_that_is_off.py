# Responsibility: Verify the console asks the server for a repair review only when the server says
# the feature is on, and fetches its configuration once a page load rather than three times.
# Boundaries: the real page, the real app, a real browser - no stubbed fetch.
from __future__ import annotations

import os

import pytest

import meshpipeline.settings.cad_repair as rcfg

pytestmark = pytest.mark.ui

# PATCHING THE SETTING ONLY WORKS WHEN THE APP IS THIS PROCESS. tests/ui/conftest's `base_url`
# serves an in-process uvicorn UNLESS UI_BROWSER_BASE_URL names an external one, which is how
# Gate C runs this suite - "UI behaviour + real-browser smoke (from the app image)". There the
# app is a container and `monkeypatch.setattr(rcfg, ...)` reaches nothing but this process's own
# copy of the module, so a test that flips the flag and expects the page to notice is asserting
# against a value the server never saw. The off-case still passed, because false is the default
# and the page then genuinely does not ask; the ON-case failed, and failed the whole deploy -
# run 49229474897, "26 passed, 1 failed". The two flag-flipping tests are therefore in-process
# only, and the invariant they exist to protect is asserted separately below against whatever
# the running server actually says.
_EXTERNAL = bool(os.environ.get("UI_BROWSER_BASE_URL"))
_in_process_only = pytest.mark.skipif(
    _EXTERNAL, reason="UI_BROWSER_BASE_URL names an external app; monkeypatching this process's "
                      "settings module cannot change what it serves")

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


@_in_process_only
def test_a_deployment_with_review_off_is_never_asked_for_one(live, monkeypatch):
    monkeypatch.setattr(rcfg, "CAD_REPAIR_REVIEW_ENABLED", False)
    assert live.evaluate(ASK) is True
    live.settle()
    assert _review_calls(live) == [], (
        "the page asked for a repair review the server has switched off; every one of these is a "
        f"409 in the user's console: {_review_calls(live)}")


@_in_process_only
def test_a_deployment_with_review_on_is_still_asked(live, monkeypatch):
    """THE CONTROL. The point is to stop a request that cannot succeed, not to stop the feature:
    with it switched on the page must still ask, or this 'fix' would have hidden a live review."""
    monkeypatch.setattr(rcfg, "CAD_REPAIR_REVIEW_ENABLED", True)
    assert live.evaluate(ASK) is True
    live.settle()
    assert _review_calls(live), (
        "the page did not ask for a repair review on a deployment that offers one - the config "
        "check is now hiding the feature instead of skipping a doomed request")


def test_the_page_asks_exactly_when_the_server_says_the_feature_is_on(live):
    """THE INVARIANT, against the app that is actually running rather than a patched copy.

    This is the one that has to hold in Gate C, where the app is the image and nothing this
    process does to `rcfg` is visible to it. It reads the flag from the server's own
    client-config and requires the page to agree with it both ways round, so it catches the fix
    hiding a live review AND the page asking for one that is switched off, whichever way the
    deployment under test happens to be configured.
    """
    live.settle()
    published = live.evaluate("""(async () => {
      const r = await fetch('/api/v1/client-config', {headers: {'X-User-Id': 'dev-user'}});
      if (!r.ok) return null;
      const d = await r.json();
      return (d && d.review && typeof d.review.enabled === 'boolean') ? d.review.enabled : null;
    })()""")
    assert published is not None, (
        "the server published no review.enabled for the page to read, so the page cannot know "
        "whether asking would 409")

    before = len(_review_calls(live))
    assert live.evaluate(ASK) is True
    live.settle()
    asked = len(_review_calls(live)) > before

    assert asked is published, (
        f"the server says review.enabled={published} and the page "
        f"{'asked' if asked else 'did not ask'}: these have to agree, or the page either hides a "
        f"live review or puts a guaranteed 409 in the console")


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
