# Responsibility: Start a shell or surface run in its own process with the model router installed, so the AI fix loop
# (engines/shell_ai_loop, AILOOP-11) can reach its model route and the decision cache from inside that run.
# Boundaries: composition only - it binds the router, a capacity controller and the decision store, then runs the
# module named exactly as `python -m <module>` would. Nothing it binds can stop the run: a part that cannot be bound
# is logged and left out (the loop then says the AI could not be reached and the mesh is delivered as made).
# Collaborates with: engines/shell_machine (starts this in place of the run's module when SHELL_AI_FIX is on),
# runtime/composition (_route_model: the decision cache's key names the route's model).
from __future__ import annotations

import logging
import runpy
import sys

logger = logging.getLogger(__name__)

#: the runs this entry may start - nothing else
MODULES = frozenset({"meshpipeline.engines.shell_run", "meshpipeline.engines.surface_run"})


def install() -> str:
    """The real router behind the decision cache, a capacity controller and the decision store, in this process.
    Returns "" when installed, else why not (said in the run's record by the loop, never raised)."""
    try:
        from meshpipeline.adapters.model_capacity.local import LocalCapacityController
        from meshpipeline.adapters.model_inference import router
        from meshpipeline.contracts import model_capacity, model_inference
        from meshpipeline.contracts.decision_cache import CachingModelRouter, MemoryDecisions, ObjectStoreDecisions
        from meshpipeline.runtime.composition import _route_model
    except Exception as exc:  # noqa: BLE001 - the run goes on without the loop
        logger.warning("shell AI entry: the model router could not be loaded (%s)", type(exc).__name__)
        return "the model router could not be loaded"
    # (the loop asks one question at a time, so this process's own controller is the whole of its admission)
    model_capacity.set_capacity_controller(LocalCapacityController())
    store = None
    try:
        from meshpipeline.adapters.object_storage.factory import build_object_store
        from meshpipeline.contracts import object_storage
        object_storage.set_object_store(build_object_store())
        store = ObjectStoreDecisions()
    except Exception as exc:  # noqa: BLE001 - answers kept for this run only; a rerun asks again
        logger.warning("shell AI entry: no object store (%s); decisions are kept for this run only",
                       type(exc).__name__)
        store = MemoryDecisions()
    model_inference.set_model_router(CachingModelRouter(router, model_of=_route_model, store=store))
    return ""


def main(argv: list[str] | None = None) -> int:
    """python -m meshpipeline.runtime.shell_ai_entry <module> <its arguments...>"""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in MODULES:
        print("usage: python -m meshpipeline.runtime.shell_ai_entry <shell or surface run module> <args...>",
              file=sys.stderr)
        return 2
    from meshpipeline.engines import shell_ai_fix
    shell_ai_fix.ENTERED[0] = True
    why = install()
    if why:
        shell_ai_fix.NOT_INSTALLED[0] = why
    sys.argv = [args[0], *args[1:]]
    runpy.run_module(args[0], run_name="__main__", alter_sys=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
