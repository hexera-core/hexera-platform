# Responsibility: THE STUDY ENGINE'S SETTINGS (workspace package 04, spec 6.2-6.5): how many worker Opus engineers build
#   at once across every study (the pool), the queue they run on, the record key each worker keeps, and the measured
#   times the estimate is made from.
# Boundaries: numbers only. The pool is shared fairly by application/study_service; the cell ceiling is
#   settings/policy.CELL_BUILD_WITHOUT_ASKING, read there, never copied here.
# Collaborates with: application/study_service.py, application/study_workers.py, adapters/pipeline_execution/celery*.py.
from __future__ import annotations

#: worker Opus engineers building at once, over every study of every part (Areen, 17 Dec: cost is not a limit; start
#: at 16). A plain constant for now: an environment override needs its line in settings/inventory.py (package 00's).
STUDY_POOL: int = 16

#: the Celery queue the workers run on, apart from the chat's geometry queue, so a study never slows another user's chat
STUDY_QUEUE = "study_workers"
#: the Celery task one worker is (adapters/pipeline_execution/celery.py)
STUDY_TASK = "worker.tasks.study_worker_turn"

#: each worker's own engineer record, beside the part's (engineer/record.py keys it as a session)
WORKER_KEY = "{sid}~w{build}"

#: a measured lead talk turn, the median of 24 on dev-areen, 15-17 Dec (chat_live_speed.md): one between rounds
LEAD_TURN_S = 25.5
#: a worker turn's own Opus calls around its build (read the brief, look, measure, pictures, report): about four
#: talk turns' worth, used only when a build time is known for the engine
WORKER_TALK_S = 4 * LEAD_TURN_S

#: a working worker that has said nothing for this long is stalled (the engineer's own stall rule,
#: engineer/routes/base.STALL_S, 20 min, doubled: a build may be quiet for a whole stall window and still be alive)
WORKER_SILENT_S = 2 * 20 * 60.0

#: the modes a brief may give its worker (contracts/workspace.WorkerMode)
WORKER_MODES = ("as_set", "fix", "free")
#: the study kinds (contracts/workspace.StudyKind)
STUDY_KINDS = ("study", "family", "region_swarm")
