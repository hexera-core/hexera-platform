# Responsibility: THE WORKSPACE'S HTTP ROUTES (contract workspace-v1 8.1) as one router: every module in this folder that
#   defines `router` (builds.py, surface.py, studies.py, versions.py ...), included in name order.
# Boundaries: no route lives here. Each package writes its own module with full paths ("/parts/{sid}/...",
#   "/versions/{id}"); api/v1/router.py mounts this router once with no prefix. A module that fails to import is logged
#   and left out, so one package's error never takes the others' routes down. deps.py is the shared part lookup.
# Collaborates with: api/v1/router.py (mounts `router`), api/v1/workspace/deps.py (part_session).
from __future__ import annotations

import importlib
import logging
import pkgutil

from fastapi import APIRouter

logger = logging.getLogger(__name__)

#: modules here that are not route modules
_NOT_ROUTES = frozenset({"deps"})


def collect(package: str = __name__, path=None) -> APIRouter:
    """One router from every module of `package` (at `path`, default its own folder) that defines `router`."""
    out = APIRouter()
    for info in sorted(pkgutil.iter_modules(path if path is not None else __path__), key=lambda m: m.name):
        if info.name.startswith("_") or info.name in _NOT_ROUTES:
            continue
        try:
            module = importlib.import_module(f"{package}.{info.name}")
        except Exception:  # noqa: BLE001 - one package's error never takes the others' routes down
            logger.warning("workspace api: %s.%s did not import; its routes are left out", package, info.name,
                           exc_info=True)
            continue
        got = getattr(module, "router", None)
        if isinstance(got, APIRouter):
            out.include_router(got)
    return out


router = collect()

__all__ = ["collect", "router"]
