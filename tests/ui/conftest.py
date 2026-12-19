# Responsibility: Serve the UI tier the page a user is served, in a real browser.
# Boundaries: the page comes from the running application, not from a file.
from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

import pytest
from _chrome import INSTALL_HINT, Browser, find_chrome, usable_chrome

REPO = Path(__file__).parents[2]


@pytest.fixture(scope="session")
def base_url():
    external = os.environ.get("UI_BROWSER_BASE_URL")
    if external:
        yield external.rstrip("/")
        return

    os.environ.setdefault("STATIC_DIR", str(REPO / "ui"))
    os.environ.setdefault("DEEPSEEK_API_KEY", "x")
    os.environ.setdefault("DEEPINFRA_API_KEY", "x")
    os.environ.setdefault("POSTGRES_PASSWORD", "x")
    # The runtime data roots default to CWD-relative ./data and ./workspaces, and
    # api/v1/upload.py mkdirs its jobs dir at IMPORT time - so importing the app below created
    # data/jobs/ in the checkout. Set before the import, as tests/unit/conftest.py does.
    _runtime = Path(tempfile.mkdtemp(prefix="meshpipeline-ui-"))
    os.environ.setdefault("DATA_ROOT", str(_runtime / "data"))
    os.environ.setdefault("JOBS_DIR", str(_runtime / "data" / "jobs"))
    os.environ.setdefault("CORPUS_DIR", str(_runtime / "data" / "corpus"))
    os.environ.setdefault("WORKSPACE_BASE", str(_runtime / "workspaces"))
    import uvicorn

    from meshpipeline.api.app import app

    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=0, log_level="error", access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 30
    while not server.started:
        if time.time() > deadline:
            raise AssertionError("the application did not start for the browser suite")
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=15)
    shutil.rmtree(_runtime, ignore_errors=True)


@pytest.fixture(scope="session")
def browser():
    endpoint = os.environ.get("CHROME_CDP_URL")
    if endpoint:
        b = Browser.remote(endpoint)
        yield b
        b.close()
        return
    binary = find_chrome()
    if binary is None:
        pytest.fail(INSTALL_HINT, pytrace=False)
    broken = usable_chrome(binary)
    if broken:
        pytest.fail(
            f"the browser on this host cannot start: {broken}\n"
            "This is the host, not the page - it fails on about:blank with no product code "
            "loaded. Run the suite against a working browser, or set CHROME_CDP_URL to one "
            "(release validation does this automatically).", pytrace=False)
    b = Browser(binary)
    yield b
    b.close()


@pytest.fixture
def page(browser):
    p = browser.new_page()
    yield p
    browser.close_page(p)


@pytest.fixture(scope="session")
def event_vocabulary():
    supplied = os.environ.get("UI_EVENT_VOCABULARY")
    if supplied:
        types, stages = json.loads(supplied)
        assert types and stages, "UI_EVENT_VOCABULARY was supplied but is empty"
        return tuple(types), tuple(stages)
    import meshpipeline.events as E

    return tuple(E.EVENT_TYPES), tuple(E.STAGES)


#: the page's own package loader (main.js bootLive -> workspace/plugins.js): the same module URL, so the same instance
PACKAGES_IN = """(async () => {
  const m = await import('/static/js/workspace/plugins.js');
  const names = await m.loaded;
  return {names, failed: [...m.failed]};
})()"""


def workspace_in(page) -> list:
    """THE WORKSPACE PACKAGES ARE IN (19 Dec): the page is ready before its packages have loaded (each is asked for
    with a HEAD, then imported), and a push sent to a package's listener before then reached nobody - on a busy machine
    a viewer card never came (hexsweep-7). Waits for the loader; a package that should be there and did not load
    fails here, by name. The names that loaded."""
    page.wait_for("!!globalThis.__hexeraWorkspacePackages", what="the workspace package loader")
    got = page.evaluate(PACKAGES_IN, timeout=60)
    assert not got["failed"], f"workspace packages did not load: {got['failed']} (loaded: {got['names']})"
    assert "chat" in got["names"], f"the chat package is not there: loaded {got['names']}"
    return got["names"]


@pytest.fixture
def live(page, base_url):
    page.open(f"{base_url}/ui", ready="document.getElementById('stage').children.length > 0")
    workspace_in(page)
    return page


def assert_clean(page, what: str) -> None:
    page.settle()
    problems = []
    if page.page_errors:
        problems.append("uncaught page errors:\n    " + "\n    ".join(page.page_errors))
    if page.console_errors:
        problems.append("console errors:\n    " + "\n    ".join(page.console_errors))
    if page.failed_requests:
        problems.append("requests a user would see fail:\n    "
                        + "\n    ".join(page.failed_requests))
    assert not problems, f"{what} did not load cleanly:\n  " + "\n  ".join(problems)
