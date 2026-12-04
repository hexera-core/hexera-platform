# Responsibility: Declare what the product is permitted to do in this deployment.
# Boundaries: policy rather than provider wiring: data collection, trace mode, retention and production enforcement.
from __future__ import annotations

import meshpipeline.settings.env as env
from meshpipeline.settings import inventory as _inventory
from meshpipeline.settings.env import (
    ConfigurationError,
    load_prompt,
    optional_env,
)

# What the STANDARD mesh machine is sized for (the Cloud Run job: 8 vCPU / 32 GiB): a flow plan past it runs on a
# bigger machine (RUN-9). It is also the base plan's sizing budget, and still the cell cap of the flow engines not yet
# on RUN-18 (snapgrid, snappy_multiregion, netgen, vmtk, gmsh) - snappyHexMesh and cfMesh grow to what the part
# needs up to CELL_BUILD_WITHOUT_ASKING below.
CELL_HARD_LIMIT: int = int(optional_env("CELL_HARD_LIMIT", "8000000"))
# RUN-18: THE SIZE A FLOW MESH IS BUILT TO WITHOUT ASKING (snappyHexMesh, cfMesh). The plan works out the cells this
# part needs (its wall, thin parts, gaps and layers) and builds up to this many without a question, routed by size
# to a machine that holds them (RUN-9); past it the mesh is built to it and the run says what the part needs, the
# rough time and what to type. A count the user typed wins over both. CELL_HARD_LIMIT stays what the STANDARD
# machine is sized for (routing only).
CELL_BUILD_WITHOUT_ASKING: int = int(optional_env("CELL_BUILD_WITHOUT_ASKING", "20000000"))

# deployment identity + request auth
ENV: str = optional_env("ENV", "dev").lower()
MESH_API_KEY: str = optional_env("MESH_API_KEY", "")
# When set, X-User-Id must carry a valid HMAC X-User-Sig; empty = dev self-asserted.
USER_TOKEN_SECRET: str = optional_env("USER_TOKEN_SECRET", "")
# FAIL CLOSED: with both secrets unset, any caller could act as any user (IDOR). Acceptable
# ONLY for genuinely-local single-tenant dev - otherwise the server refuses to start.
_AUTH_OPTIONAL_ENVS = frozenset({"dev", "development", "local", "test", "testing", "ci"})


# THE environment classification, and the only one. Everything that must behave differently in a
# hosted deployment asks this question instead of comparing ENV to a string: `ENV == "production"`
# reads like a hardening check but silently exempts every other hosted name an operator might
# choose - staging, prod, hosted - which is precisely how those deployments came to start with
# wildcard CORS and no database credential while production refused.
#
# It is deliberately phrased as "does this environment REQUIRE hardening", not "is this
# production": the answer is true for everything except the names below, so an unrecognised value
# fails closed rather than being quietly treated as development.
#
# Normalization matches what this module already applied to ENV above - `.lower()`, and nothing
# else. Whitespace is NOT stripped, so ENV=" dev " is not the dev environment and is hardened;
# that is the existing behaviour and the safe direction, so it is preserved exactly.
def requires_hardened_runtime(environment: str) -> bool:
    return environment.lower() not in _AUTH_OPTIONAL_ENVS


if requires_hardened_runtime(ENV):
    _missing = [n for n, v in (("MESH_API_KEY", MESH_API_KEY),
                               ("USER_TOKEN_SECRET", USER_TOKEN_SECRET)) if not v]
    if _missing:
        raise ConfigurationError(
            f"ENV={ENV!r} is not a recognised dev environment, but "
            f"{' and '.join(_missing)} {'is' if len(_missing) == 1 else 'are'} unset. "
            "The API would accept self-asserted identities. Set both secrets for a multi-tenant "
            "deployment, or use ENV=dev for genuinely local single-tenant use.")
CORS_ORIGINS: list = optional_env("CORS_ORIGINS", "*").split(",")
# THE CROSS-TENANT READ CREDENTIAL, and the only one in this product. Every other credential
# resolves to ONE tenant and everything downstream scopes on it; the admin billing routes
# deliberately do not scope, because an operator asking "which customers are past due" is asking
# across all of them.
#
# IT IS ITS OWN SECRET rather than a reuse of MESH_API_KEY. MESH_API_KEY is held by the console,
# the worker and the mesh executor - three services that have no business reading another tenant's
# ledger - and overloading it would silently widen all three. A separate name also means rotating
# this one does not restart the fleet.
#
# BLANK REFUSES THE ROUTES ENTIRELY. There is no default, and no deployment gets cross-tenant
# access by forgetting to set something.
ADMIN_API_KEY: str = optional_env("ADMIN_API_KEY", "")

# job quotas + retention
MAX_JOBS_PER_OWNER: int         = int(optional_env("MAX_JOBS_PER_OWNER", "5"))
MAX_CONCURRENT_JOBS: int        = int(optional_env("MAX_CONCURRENT_JOBS", "20"))
# WHAT A NEW ACCOUNT IS GIVEN, in whole credits, and the only place the number lives. 0 disables
# the grant without a code change. What a credit is WORTH is deliberately not decided here or
# anywhere else yet - see the design's decision 8.
SIGNUP_GRANT_CREDITS: int = int(optional_env("SIGNUP_GRANT_CREDITS", "100"))
# WHICH ADDRESSES GET AN ACCOUNT BUT NOT THE FREE GRANT: disposable inboxes, by domain. Read by
# application/signup_claims.py. The default list lives in the catalogue beside the declaration.
SIGNUP_GRANT_WITHHELD_DOMAINS: str = optional_env("SIGNUP_GRANT_WITHHELD_DOMAINS",
                                                  _inventory.DEFAULT_WITHHELD_DOMAINS)
# WHAT ONE SUCCEEDED JOB COSTS, in whole credits: a flat admission charge plus the mesh's own
# wall-clock minutes. Two parts because the two costs are real and different - every job pays for
# the fixed work of intake, review and artifact handling, and a long mesh additionally pays for the
# executor it occupied.
#
# WALL CLOCK, not CPU: it is what `simulation_jobs.started_at`/`ended_at` already record, and it is
# what the Cloud Run mesh job is billed on upstream. A metric the row does not carry would have to
# be invented, and an invented cost is the thing a customer disputes first.
#
# A FAILED JOB COSTS NOTHING. The pipeline has several failure paths that can burn hours, and
# charging for them would make this product's worst days its most expensive ones for the customer.
# See application/metering_service.py, which is the only caller.
JOB_BASE_CREDITS: int = int(optional_env("JOB_BASE_CREDITS", "10"))
CREDITS_PER_MESH_MINUTE: int = int(optional_env("CREDITS_PER_MESH_MINUTE", "1"))
# WHETHER A TENANT WITHOUT A PAID PLAN IS REFUSED A JOB ITS BALANCE CANNOT COVER. On by default,
# because the alternative is that a signup grant is an unlimited free tier: nothing else stops a
# new account running meshes after its credits are gone. Turn it off only where nobody can buy a
# plan and everybody is trusted - a personal dev environment - never on a public deployment. See
# application/spend_gate.py.
CREDIT_GATE_ENABLED: bool = optional_env("CREDIT_GATE_ENABLED", "true").lower() == "true"
# WHETHER an unrecognised Identity Platform account may provision itself one. This is the REAL
# gate and it lives on the API, not the console: anyone can create an Identity Platform account
# directly against the project's public web API key, so a console that merely hides the sign-up
# form is not a gate at all.
CONSOLE_SIGNUP_ENABLED: bool = optional_env("CONSOLE_SIGNUP_ENABLED", "true").lower() == "true"
# THE IDENTITY PLATFORM PROJECT this deployment accepts tokens from, and the audience every
# presented token is checked against. Empty means no token verifies - which is the correct
# posture for a deployment that has not been given a project, and is why the verifier refuses
# rather than comparing `aud` against the empty string.
FIREBASE_PROJECT_ID: str = optional_env("FIREBASE_PROJECT_ID", "")
#: How long a retryable reconciliation failure waits before it may be claimed again. The
#: sweep runs far more often than a transient object-store fault clears, so without a delay
#: the five attempts RECONCILE_MAX_RETRIES allows are spent in five consecutive sweeps.
RECONCILE_RETRY_DELAY_SECONDS: int = int(optional_env("RECONCILE_RETRY_DELAY_SECONDS", "300"))
FAILED_JOB_RETENTION_HOURS: int = int(optional_env("FAILED_JOB_RETENTION_HOURS", "24"))
UPLOAD_RETENTION_DAYS: int      = int(optional_env("UPLOAD_RETENTION_DAYS", "30"))
STALLED_JOB_TIMEOUT_HOURS: int  = int(optional_env("STALLED_JOB_TIMEOUT_HOURS", "4"))

# durable graph checkpointing is MANDATORY outside genuinely-local dev/test. A silent
# fallback from AsyncPostgresSaver to MemorySaver would make a mid-run restart re-run from scratch
# (duplicate native/model work), lose in-flight state, or drop durable worker fencing - with NO
# operator signal. Detected from the same robust env set as auth (not a fragile ENV=="production"
# string): any non-dev environment REQUIRES a durable checkpointer, and the pipeline refuses to run
# without one (failing the job truthfully before expensive work).
# CRUCIALLY, a hosted/multi-tenant deployment CANNOT re-enable in-process checkpoints by an ordinary
# env value. Outside the dev set this flag is FORCED true, and an explicit REQUIRE_DURABLE_CHECKPOINTER
# =false is treated as a fatal misconfiguration (refuse to start) rather than silently honoured - so
# there is no environment-variable path to MemorySaver in production. Only genuinely-local dev/test
# (ENV in the dev set) may opt into MemorySaver, and only by leaving this at its dev default (false).
_require_ck_raw = optional_env("REQUIRE_DURABLE_CHECKPOINTER", "").strip().lower()
if requires_hardened_runtime(ENV):
    if _require_ck_raw in ("false", "0", "no", "off"):
        raise ConfigurationError(
            f"ENV={ENV!r} is a non-dev (hosted/multi-tenant) environment, but "
            "REQUIRE_DURABLE_CHECKPOINTER is set to a false-y value. Durable graph checkpointing "
            "cannot be disabled outside genuinely-local dev/test - in-process MemorySaver would make "
            "a mid-run restart re-run from scratch and would drop durable worker fencing. Remove the "
            "override (it is forced on here) or use ENV=dev for local single-tenant use.")
    REQUIRE_DURABLE_CHECKPOINTER: bool = True
else:
    REQUIRE_DURABLE_CHECKPOINTER = _require_ck_raw in ("true", "1", "yes", "on")

# LAYER-COVERAGE CAVEAT DELIVERY (reviewer-fairness follow-on, adversarially reviewed
# 2026-08-26): a solver-ready mesh whose ONLY review miss is prism-layer coverage may deliver
# with a stated caveat instead of a terminal failure. The floor is AREAL coverage percent
# (the snappy 'Added N out of M cells' headline) keyed by flow topology - an ABSENT key means
# the caveat path is CLOSED for that topology (only external ships in v1; internal flow is
# more layer-critical and needs its own reviewed floor). The per-patch minimum is achieved
# THICKNESS percent - one effectively-bare wall patch keeps the failure a failure. These
# constants must never leak into prompt-rendered text (the criteria row threshold stays 0.0).
LAYER_CAVEAT_FLOOR_PCT: dict = {
    "external": float(optional_env("LAYER_CAVEAT_FLOOR_PCT_EXTERNAL", "40")),
}
LAYER_CAVEAT_PATCH_MIN_THICKNESS_PCT: float = float(
    optional_env("LAYER_CAVEAT_PATCH_MIN_THICKNESS_PCT", "10"))

# PRODUCT MODES - built once, by the one authority that also refuses an unsupported combination.
# Retention (collection) and publication (disclosure) are separate questions and are not allowed
# to imply one another; settings/modes.py is where both are declared and validated together.
from meshpipeline.settings.modes import (  # noqa: E402
    ProductModes,
    load_product_modes,
)

MODES: ProductModes = load_product_modes()

# OBSERVABILITY - how this process reports on itself. Its defaults live in the catalogue and are
# read here once, so no consumer keeps a second copy.
from meshpipeline.settings.observability import (  # noqa: E402
    ObservabilitySettings,
    load_observability,
)

OBSERVABILITY: ObservabilitySettings = load_observability()

# feature flags / safety switches
SOLVABILITY_GATE_ENABLED: bool = optional_env("SOLVABILITY_GATE_ENABLED", "true").lower() == "true"
DOMAIN_EXTENT_GATE_ENABLED: bool = optional_env("DOMAIN_EXTENT_GATE_ENABLED", "true").lower() == "true"
# the engine fallback ladder (pipeline/engine_fallback.py): a run whose engine cannot mesh the
# shape moves to the next engine that delivers the same approved mesh
ENGINE_FALLBACK_ENABLED: bool = optional_env("ENGINE_FALLBACK_ENABLED", "true").lower() == "true"
# the CFD ladder's last rung (pipeline/cfd_wrap.py, LAD-cfd-5): a flow run whose engines all failed
# on the surface as drawn meshes a wrapped copy of it once
CFD_WRAP_ENABLED: bool = optional_env("CFD_WRAP_ENABLED", "true").lower() == "true"
CFD_WRAP_TIME_S: int = int(optional_env("CFD_WRAP_TIME_S", "7200"))
# TIME-tmp1 (contracts/run_clock.py): the most a whole flow run is held to - every engine it tries and the wrap rung -
# whatever its plan predicts; the bound under it is set from the plan's cells and the machine
CFD_RUN_TIME_CEILING_S: int = int(optional_env("CFD_RUN_TIME_CEILING_S", "3600"))
# the hex core's WRAPPED attempt (engines/bodyfit/wrapped_run.py, LAD-cfd-30): at most this long of a user's time, on
# top of its 60% share of the job, unless the user asked for the detail or said to wait
BODYFIT_WRAPPED_ATTEMPT_MAX_S: int = int(optional_env("BODYFIT_WRAPPED_ATTEMPT_MAX_S", "3600"))
# THE VERDICT BY MEASURED LIMITS (docs/RULES.md VER-1..4, engines/verdict_limits.py). Off = SHADOW:
# the review-led verdict still decides, and the limits verdict is worked out beside it, logged and
# written into the run's why record so the two can be compared. On = the measured limits decide
# pass, delivered with concerns or fail; the AI reviewer only adds notes, shown to the customer as
# notes - it can no longer change a status, start a rebuild or a bonus attempt, or fail a job.
VERDICT_BY_LIMITS: bool = optional_env("VERDICT_BY_LIMITS", "false").lower() == "true"

# the CAD fidelity checks (engines/cad_fidelity.py): a sound mesh that is not the part - its
# boundary off the CAD, part of the CAD missing, the volume far off - is rebuilt (off = every
# miss is only said beside the delivered mesh; the numbers are recorded either way)
CAD_FIDELITY_RETRY_ENABLED: bool = optional_env("CAD_FIDELITY_RETRY_ENABLED", "true").lower() == "true"
MESH_SCRIPT_SCAN_ENABLED: bool = optional_env("MESH_SCRIPT_SCAN_ENABLED", "true").lower() == "true"
RUN_PYTHON_REQUIRE_SANDBOX: bool = optional_env("RUN_PYTHON_REQUIRE_SANDBOX", "true").lower() == "true"

# viewer / dispute policy (served to the frontend via GET /api/v1/client-config)
VIEWER_GRID_PX: float          = float(optional_env("VIEWER_GRID_PX", "2.5"))
VIEWER_FINE_FILL: float        = float(optional_env("VIEWER_FINE_FILL", "8"))
VIEWER_FRAME_FRAC: float       = float(optional_env("VIEWER_FRAME_FRAC", "0.85"))
VIEWER_FLAG_SPAN_FACTOR: float = float(optional_env("VIEWER_FLAG_SPAN_FACTOR", "2.5"))
DISPUTE_MAX_FLAGS: int         = int(optional_env("DISPUTE_MAX_FLAGS", "20"))

# shared prompt registry (prompts/<agent>/<role>.txt)
# All THREE agent roles load their general contract from here. The Builder used to have none: its
# shared behaviour was duplicated across five engine-local Python constants, so the role could not
# be read or reviewed anywhere. The engine bundles still own their differentiated instructions -
# this file holds only what is true of the Builder whatever engine it drives.
REQUIRED_PROMPTS: list[tuple[str, str]] = [
    ("reviewer_system",        "reviewer/system.txt"),
    ("intake_system",          "intake/system.txt"),
    ("builder_system",         "builder/system.txt"),
]


class Prompts:
    reviewer_system: str
    intake_system: str
    builder_system: str


def _load_all_prompts() -> Prompts:
    # module-qualified so a test that patches settings.env.PROMPTS_DIR (or PROMPTS_DIR here)
    # before re-loading is honoured rather than reading a value bound at import.
    prompts_dir = env.PROMPTS_DIR
    if not prompts_dir.exists():
        raise ConfigurationError(
            f"Prompts directory not found: {prompts_dir}\nCreate this directory and add all "
            f"required prompt files: {[fname for _, fname in REQUIRED_PROMPTS]}")
    p = Prompts()
    for attr, fname in REQUIRED_PROMPTS:
        setattr(p, attr, load_prompt(prompts_dir / fname))
    return p


prompts: Prompts = _load_all_prompts()
