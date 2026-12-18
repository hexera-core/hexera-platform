# Responsibility: The workspace smoke test (spec Part 5, B1): on ?mock=1 every window the page registers opens - the
#                 Viewer, Builds and each package's - one after another and stacked under the Viewer, each with
#                 something in it, and the page logs no error and loses no asset on the way.
# Boundaries: the page is the shipped one with whatever packages have landed; ?mock=1 stands in for the server.
from __future__ import annotations

import pytest
from conftest import assert_clean

pytestmark = pytest.mark.ui


def test_every_registered_window_opens_on_mock_with_no_console_errors(page, base_url):
    page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    page.evaluate("localStorage.clear()")
    page.open(f"{base_url}/ui?mock=1", ready="document.getElementById('stage').children.length > 0")
    page.wait_for("document.documentElement.dataset.wsDemo === 'ready'", timeout=90, what="the demo part")
    page.wait_for("(async () => { await globalThis.__hexeraWorkspacePackages; return true; })()", timeout=60,
                  what="the packages")
    ids = page.evaluate("(async () => (await import('/static/js/workspace/registry.js')).windows().map((w) => w.id))()")
    seen = {}
    for wid in ["viewer", "builds", *[i for i in ids if i not in ("viewer", "builds")]]:
        page.evaluate(f"(async () => (await import('/static/js/workspace/registry.js')).openWindow('{wid}', {{}}))()")
        page.settle(0.6)
        seen[wid] = page.evaluate(f"""(() => {{
          const wb = document.getElementById('workbench');
          const el = '{wid}' === 'viewer' ? wb.querySelector(':scope > .viewer:not([hidden])')
            : ('{wid}' === 'builds' ? (wb.querySelector(':scope > .ws-pane[data-w="builds"]:not([hidden])')
                                       || document.querySelector('.v-bar > .ws-builds[open]'))
                                    : wb.querySelector(':scope > .ws-pane[data-w="{wid}"]:not([hidden])'));
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return {{ w: Math.round(r.width), h: Math.round(r.height), filled: el.textContent.trim().length > 0
                    || !!el.querySelector('canvas, svg, img') }};
        }})()""")
    missing = [w for w, s in seen.items() if not s or not s["filled"] or s["w"] < 100]
    assert not missing, f"windows that did not open with something in them: {missing} ({seen})"
    # each package window with an icon in the top row stacked under the Viewer (a window without one, such as
    # Checks, opens from its cards and links only: it was opened above)
    icons = page.evaluate("[...document.querySelectorAll('.ws-win')].map((b) => b.dataset.w)")
    for wid in [i for i in ids if i not in ("viewer", "builds") and i in icons]:
        page.evaluate("(async () => (await import('/static/js/workspace/registry.js')).openWindow('viewer', {}))()")
        page.evaluate(f"document.querySelector('.ws-win[data-w=\"{wid}\"]') && document.querySelector('.ws-win[data-w=\"{wid}\"]')"
                      ".dispatchEvent(new MouseEvent('click', {bubbles: true, shiftKey: true}))")
        page.settle(0.6)
        assert page.evaluate("document.getElementById('workbench').dataset.wsShow") in (f"viewer {wid}", "viewer"), wid
    assert_clean(page, "every workspace window opened")
