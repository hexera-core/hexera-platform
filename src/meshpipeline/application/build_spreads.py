# Responsibility: ONE BUILD'S SPREADS, wherever its mesh was made (the Plot view and Opus's plot): a job's from its stored
#   mesh, a study build's from the counts its worker kept; and one line when there are none.
# Boundaries: reads only. The counting is render/plot_spreads; the caller checks whose part the build is in.
# Collaborates with: render/plot_spreads.py, application/study_workers.py (a study build's own folder),
#   api/v1/workspace/builds.py and engineer/ws_tools/chat_screen.py (the two callers).
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: the builds that delivered a mesh
WITH_MESH = ("passed", "notes")


async def spreads_for(build: Mapping[str, Any]) -> dict:
    """{"build", "default", "measures", "note"}; no measures and the reason in `note` when there is nothing to plot.
    Raises only on a store that cannot be read."""
    from meshpipeline.render import plot_spreads as PS
    n = int(build["number"])
    got = None
    study = build.get("study_id")
    if build.get("status") == "building":
        return {"build": n, "default": None, "measures": [], "note": f"Build #{n} is still building."}
    if build.get("job_id"):
        got = await PS.of_job(str(build["job_id"]))
    elif study:
        from meshpipeline.application.study_workers import spreads_key
        got = await PS.stored(spreads_key(str(study), n))
    if got is None:
        why = (f"Build #{n} was made in a study before its elements were counted, so there is nothing to plot."
               if study and not build.get("job_id") and build.get("status") in WITH_MESH
               else f"Build #{n} has no mesh to plot.")
        got = {"default": None, "measures": [], "note": why}
    return {"build": n, **got}


__all__ = ["WITH_MESH", "spreads_for"]
