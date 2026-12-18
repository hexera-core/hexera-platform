# Responsibility: The workspace packages' Opus tools, prompt text and hooks, one module per package (builds.py,
#   chat_screen.py, checks_compare.py, worker.py, study_lead.py, region_swarm.py, versions.py ...).
# Boundaries: nothing is imported here. engineer/ws_registry.load_all() imports every module in this folder (sorted by
#   name), and each module registers itself with ws_registry.tool / prompt / hook. A module whose name starts with "_" is
#   not loaded (a package's private helpers).
