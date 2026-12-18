"""Makes this directory a package so its `conftest` does not collide.

Without this file pytest imports this folder's `conftest.py` under the bare module name `conftest`, the same name
78 test modules import `tests/unit/conftest.py` by (`from conftest import ...`). A run that names this folder and
another (`pytest tests/unit/workspace tests/unit/application`) then fails to collect those modules
(`cannot import name 'FakePublisher' from 'conftest'`). As a package it is imported as `workspace.conftest`.
"""
