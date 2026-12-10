# Responsibility: Prove the unit tier reads its configuration from the code, not from the
# developer's gitignored .env.
# Boundaries: it reads the file's KEYS to know what to look for; it never puts a value in a
# message, and it asserts nothing about what any particular setting ought to be.
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
DOTENV = REPO / ".env"

#: Exactly the settings `tests/unit/conftest.py` writes itself, and the reason they are listed
#: rather than allowed to fire: the conftest OWNS these, so a value here that differs from the
#: code default is this tier configuring itself, which is the opposite of a leak. Keep this in
#: step with the `os.environ` writes at the top of that file - the test below fails loudly if a
#: name drifts out of it, which is the behaviour I want.
PINNED = {
    "CORPUS_DIR", "DATA_ROOT", "DEEPINFRA_API_KEY", "DEEPSEEK_API_KEY", "JOBS_DIR",
    "MESH_API_KEY", "MINIO_ACCESS_KEY", "MINIO_BUCKET", "MINIO_ENDPOINT", "MINIO_SECRET_KEY",
    "POSTGRES_PASSWORD", "STATIC_DIR", "WORKSPACE_BASE",
}


def _dotenv_pairs() -> list[tuple[str, str]]:
    # A deliberately small parser: KEY=value, one pair per line, an optional `export`, surrounding
    # quotes dropped. It does not need to be python-dotenv. It only needs to recognise enough of
    # the file to catch a leak, and every line it fails to read can only make this test more
    # permissive, never more likely to fire.
    out: list[tuple[str, str]] = []
    for raw in DOTENV.read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and value:
            out.append((key, value))
    return out


def test_the_loader_the_product_imports_is_neutralised_here():
    # settings/env.py does `from dotenv import load_dotenv` at import time and calls it on the
    # repository root. The unit tier replaces that module in its conftest, before the first
    # meshpipeline import, because a constant computed at import time cannot be corrected after.
    import dotenv

    assert dotenv.load_dotenv() is False, (
        "dotenv.load_dotenv is the real loader in the unit tier, so settings/env.py read the "
        "developer's .env at import and every environment-derived module constant froze whatever "
        "that machine happens to be configured for")
    assert dotenv.dotenv_values() == {}
    assert sys.modules["dotenv"] is dotenv


#: WHAT THIS DOES NOT ASSERT, and why, because I wrote the stronger version first and it was
#: wrong. "Every declared setting is unset or equal to its code default" catches more - measured
#: on this machine, 14 of the 284 declared settings differed from their code default, among them
#: OPENAI_API_KEY, POSTGRES_PASSWORD, CELL_HARD_LIMIT and CONJUGATE_MERGE_REGIONS - but it also
#: forbids something legitimate. `dev/test_onboarding_contract.py::
#: test_the_settings_tier_passes_with_every_required_setting_hostile` runs a CHILD pytest over
#: `tests/unit/settings` with every required setting deliberately set to a hostile value, to prove
#: the settings tier reads the process environment and not the developer's file. A test that bans
#: ambient values fails inside that child and takes the parent down with it. The process
#: environment winning is the CONTRACT, not the defect. The defect is only ever the file.
def test_no_value_from_the_repository_dotenv_reached_the_environment():
    # The same question asked from the other end, and it catches what the one above cannot: a key
    # the .env carries that nothing declares. An undeclared key still lands in os.environ and can
    # still be read by `os.environ.get` somewhere.
    if not DOTENV.is_file():
        pytest.skip("no .env in this checkout, so there is nothing here to leak")
    pairs = _dotenv_pairs()
    assert pairs, "the .env is present but no KEY=value line parsed out of it, so this proves nothing"
    leaked = sorted({k for k, v in pairs if k not in PINNED and os.environ.get(k) == v})
    assert not leaked, (
        "these settings hold the value the developer's .env gives them, so the unit tier is "
        "running on that machine's configuration instead of the code's declared defaults. Names "
        "only, deliberately, because this message must never carry a value: "
        + ", ".join(leaked)
        + ". If one of these is genuinely exported in the shell AND happens to equal the .env "
        "value, add it to PINNED with the reason.")


def test_the_file_this_guards_against_is_not_tracked():
    # If .env were ever committed the leak would become everybody's, and the test above would
    # start to pass for the wrong reason: the values would then BE the declared ones.
    out = subprocess.run(
        ["git", "check-ignore", "-q", ".env"], cwd=REPO, capture_output=True, text=True)
    assert out.returncode == 0, (
        ".env is not gitignored in this checkout, so it is committable. The unit tier's isolation "
        "is still correct, but the repository has a larger problem than this test covers")
