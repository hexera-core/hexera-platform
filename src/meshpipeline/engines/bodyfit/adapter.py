# Responsibility: Bind the body-fitted route to the runtime engine seam.
# Boundaries: a thin forwarder to this bundle's runner; it holds no mesher logic.
from __future__ import annotations


class ENGINE:
    name = "bodyfit"

    def __getattr__(self, item: str):
        from meshpipeline.engines.bodyfit import runner
        return getattr(runner, item)
