# Responsibility: Declare every supported setting once: its default, whether it is required or secret, and its purpose.
# Owns: the grouped inventory, the generated .env, and the register of removed names.
# Boundaries: THE source for configuration.
from __future__ import annotations

import re
import sys
from dataclasses import dataclass

#: WHERE a setting is meant to be seen. Every omission from the generated .env.example is
#: explained by this field: the generator has no exception list, so a setting cannot be dropped
#: from the template without saying so here.
#:   template  a developer/operator turns this knob; it is written to .env.example
#:   internal  an advanced control the product supports but does not put in front of an operator;
#:             real, documented in the catalogue, deliberately absent from the ordinary template
#:   external  set by the platform or a library rather than by a person editing .env (a Cloud Run
#:             injection, an SDK's own variable, a value Compose computes)
EXPOSURES = ("template", "internal", "external")

#: WHO reads it. `app` means this process reads it through the settings loader; the others name a
#: consumer outside src/, which is why such an entry can be declared and still never appear in an
#: AST scan of the application.
CONSUMERS = ("app", "compose", "make", "sdk")

#: What the value is parsed as, so a reader and the catalogue cannot disagree about the shape.
KINDS = ("str", "int", "float", "bool", "path", "list", "url")


#: Disposable-inbox providers whose addresses never receive the free signup grant. A starting set,
#: not a complete one: SIGNUP_GRANT_WITHHELD_DOMAINS replaces it per deployment.
DEFAULT_WITHHELD_DOMAINS = ",".join((
    "mailinator.com", "guerrillamail.com", "guerrillamail.net", "sharklasers.com",
    "10minutemail.com", "temp-mail.org", "tempmail.com", "yopmail.com", "trashmail.com",
    "getnada.com", "dispostable.com", "maildrop.cc", "mailnesia.com", "throwawaymail.com",
    "fakeinbox.com", "mintemail.com", "emailondeck.com", "tempr.email", "moakt.com",
))


@dataclass(frozen=True)
class EnvVar:
    name: str
    default: str = ""       # value written to a generated .env; blank means optional/disabled or a required value the user must supply
    required: bool = False  # a real value must be supplied before a real mesh job can run
    secret: bool = False    # a real credential; the inventory never carries one, so a generated .env never prints one
    help: str = ""          # one line; becomes the comment above the var in a generated .env
    kind: str = "str"       # one of KINDS: the type the reader coerces to
    exposure: str = "template"   # one of EXPOSURES: see above; decides .env.example membership
    consumer: str = "app"        # one of CONSUMERS: who actually reads the variable
    #: A default that is not a literal but a documented function of ANOTHER declared setting, e.g.
    #: "<DATA_ROOT>/jobs". The catalogue records the RELATIONSHIP; settings/runtime.py resolves it.
    #: This is not a dynamic environment NAME: the name is fixed and declared; only the value is
    #: computed, which is what keeps a machine-specific absolute path out of the template.
    derived: str = ""
    #: The fallback the CODE uses when the variable is unset, when that must differ from the value
    #: the template seeds. A secret is the honest case: `.env.example` seeds POSTGRES_PASSWORD so a
    #: fresh local stack works, while the code must fall back to empty so a deployment that forgot
    #: to set one fails closed instead of quietly running on a published dev password.
    runtime_default: str | None = None

    def code_default(self) -> str:
        return self.default if self.runtime_default is None else self.runtime_default

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"{self.name}: kind {self.kind!r} is not one of {KINDS}")
        if self.exposure not in EXPOSURES:
            raise ValueError(f"{self.name}: exposure {self.exposure!r} is not one of {EXPOSURES}")
        if self.consumer not in CONSUMERS:
            raise ValueError(f"{self.name}: consumer {self.consumer!r} is not one of {CONSUMERS}")
        if self.derived and self.default:
            raise ValueError(
                f"{self.name}: a derived default and a literal default are two answers to the "
                "same question: declare one")


@dataclass(frozen=True)
class Group:
    title: str
    vars: list[EnvVar]
    note: str = ""          # short block comment above the group


#: The one reason the five retired data-layout names share.
_RETIRED_DATA_LAYOUT = (
    "retired. The data layout is DATA_ROOT (default ./data) with jobs/<job-id>/ (always) and "
    "corpus/<job-id>/ (DATA_COLLECTION_ENABLED only): set DATA_ROOT / JOBS_DIR / CORPUS_DIR.")

# Settings DELETED without an alias, and why. A removed name is rejected at startup rather than
# ignored: silently accepting a stale variable is how an operator's configured value ends up
# meaning something it never meant. THE authority: nothing else may keep a second list.
REMOVED: dict[str, str] = {
    "REVIEWER_MAX_TOOL_CALLS":
        "renamed to REVIEWER_MAX_ROUNDS: it limits provider ROUNDS, not tool calls. The old "
        "name is not reused: a value set for a round budget must not silently become a "
        "tool-call budget.",
    "TRACE_CAPTURE_ENABLED":
        "deleted. It gated a trace.jsonl file nothing read, and because it wrapped the durable "
        "write it silenced capture entirely: so a deployment that had collection on got no "
        "records. DATA_COLLECTION_ENABLED is the one switch.",
    "EXPORT_CONVERSATION_DATA":
        "deleted. It gated the whole corpus sample rather than the conversation, and only ever "
        "applied behind DATA_COLLECTION_ENABLED.",
    "DEBUG_ENDPOINTS_ENABLED":
        "deleted with the /api/v1/debug routes it guarded. Nothing consumed them.",
    "OBJECT_STORE_BACKEND":
        "deleted. 'minio' was the only accepted value. The mesh-job exchange on GCS is addressed "
        "by the mesh adapter, not by this setting.",
    "MINIO_USE_SSL":
        "deleted. The object store is a service on the local stack, reached over plain HTTP.",
    "EVENTS_LOG_TTL_HOURS":
        "deleted with the sweep it configured, which expired a file nothing wrote any more.",
    "MESH_BACKEND":
        "deleted. The application always delegates meshing to the Cloud Run mesh job; it never "
        "meshes on the machine serving the UI. The native test tiers bind the local runner "
        "themselves and need no deployment setting.",
    # The data-layout names. These were refused by a SECOND hand-maintained tuple inside
    # settings/runtime.py, so "the removed names" had two answers and only one of them was
    # documented. Merged here so there is one authority; runtime now iterates this mapping.
    "PLANNER_TIMEOUT_SECONDS":
        "removed. The planner's per-attempt ceiling is PLANNER_TIMEOUT, one of the twelve declared "
        "settings of the planner model route. The old name briefly survived as the route's default "
        "and now controls nothing, so it is refused rather than read and discarded.",
    "OUTPUTS_BASE": _RETIRED_DATA_LAYOUT,
    "UPLOADS_BASE": _RETIRED_DATA_LAYOUT,
    "UPLOAD_STAGING_ROOT": _RETIRED_DATA_LAYOUT,
    "RUNTIME_DATA_ROOT": _RETIRED_DATA_LAYOUT,
    "RUNTIME_SAMPLES_DIR": _RETIRED_DATA_LAYOUT,
}


#: THE route matrix. Six roles, twelve settings each: seventy-two explicit names, declared here and
#: nowhere else. settings/routes.py used to build these names with f"{prefix}_{suffix}", which
#: meant the supported configuration surface existed only as a formula: nothing could list it,
#: the template could not carry it, and a typo in an operator's .env was indistinguishable from a
#: setting the product does not have. The repetition below is the point.
#:
#: (role, prefix, provider, model, timeout, attempts, backoff_base, backoff_max, budget, queue)
#:
#: BUDGET IS A PROPERTY OF THE QUOTA DOMAIN (provider:account:model), not of the role - see the
#: CONCURRENCY_BUDGET help below. routes.domain_budget() takes the max() across the roles sharing
#: a domain, so roles that share one carry the SAME number here; a disagreement within a domain
#: does not buy the smaller role a smaller share, it just means nobody chose the ceiling. Moving
#: a role to another provider or model therefore moves it between pools: these numbers travel
#: with the provider/model columns and must be re-decided alongside them.
#:
#: The two shipped domains, and what their ceilings restore. Before every role was consolidated
#: onto openai, builder+planner had 8 on GLM-5.2 and visual_reviewer had 8 to itself on
#: Qwen-Thinking; intake had 16 on v4-pro and summarizer 8 on v4-flash. All three terra roles run
#: inside every mesh job, the ceiling is fleet-wide (Redis-backed, shared by API and workers),
#: and a queue deadline exceeded FAILS the job as OVERLOAD - no route has a standby - so a
#: collapsed pool costs jobs rather than slowing them.
#:   gpt-5.6-terra  16 = builder+planner's 8 + visual_reviewer's 8
#:   gpt-5.6-luna   24 = intake's 16 + summarizer's 8
ROUTE_MATRIX: list[tuple[str, str, str, str, str, str, str, str, str, str]] = [
    ("intake",     "INTAKE",            "openai",    "gpt-5.6-luna",
     "120.0",  "5", "5.0",  "60.0",  "24", "15.0"),
    ("builder",    "BUILDER",           "openai",    "gpt-5.6-terra",
     "1800.0", "3", "15.0", "120.0", "16", "30.0"),
    ("visual_reviewer", "VISUAL_REVIEWER", "openai",  "gpt-5.6-terra",
     "1800.0", "3", "5.0",  "60.0",  "16", "30.0"),
    ("summarizer", "SEARCH_SUMMARIZER", "openai",    "gpt-5.6-luna",
     "60.0",   "2", "2.0",  "15.0",  "24", "10.0"),
    ("planner",    "PLANNER",           "openai",    "gpt-5.6-terra",
     "1800.0", "3", "15.0", "120.0", "16", "30.0"),
    # AILOOP-11: the shell AI fix loop's eyes (engines/shell_ai_decide), its own role so it can be
    # pointed at another model without moving the visual reviewer. Shares terra's domain, so 16.
    ("shell_fixer", "SHELL_FIXER",      "openai",    "gpt-5.6-terra",
     "300.0",  "2", "5.0",  "60.0",  "16", "30.0"),
]

#: suffix -> (kind, help). The per-route default comes from ROUTE_MATRIX; everything else about
#: the setting is the same whichever role it belongs to.
ROUTE_SUFFIXES: list[tuple[str, str, str]] = [
    ("PROVIDER",           "str",   "which supported provider serves this role"),
    ("MODEL",              "str",   "the model identifier sent to that provider"),
    ("ACCOUNT",            "str",   "quota account; roles sharing one provider+account+model share a concurrency domain"),
    ("STANDBY_PROVIDER",   "str",   "optional second provider; set together with the standby model or startup refuses"),
    ("STANDBY_MODEL",      "str",   "optional second model; set together with the standby provider or startup refuses"),
    ("STANDBY_ACCOUNT",    "str",   "quota account for the standby; read only when a standby is configured"),
    ("TIMEOUT",            "float", "per-attempt ceiling in seconds"),
    ("MAX_ATTEMPTS",       "int",   "attempts before the role fails"),
    ("BACKOFF_BASE",       "float", "first retry delay in seconds"),
    ("BACKOFF_MAX",        "float", "retry delay ceiling in seconds"),
    ("CONCURRENCY_BUDGET", "int",   "in-flight calls allowed for this role's quota domain"),
    ("QUEUE_DEADLINE",     "float", "seconds a call may wait for admission before the standby is considered"),
]


def _route_default(row: tuple, suffix: str) -> str:
    _, _, provider, model, timeout, attempts, bo_base, bo_max, budget, queue = row
    return {"PROVIDER": provider, "MODEL": model, "ACCOUNT": "default",
            "STANDBY_PROVIDER": "", "STANDBY_MODEL": "", "STANDBY_ACCOUNT": "default",
            "TIMEOUT": timeout, "MAX_ATTEMPTS": attempts, "BACKOFF_BASE": bo_base,
            "BACKOFF_MAX": bo_max, "CONCURRENCY_BUDGET": budget, "QUEUE_DEADLINE": queue}[suffix]


def route_setting_name(prefix: str, suffix: str) -> str:
    # Used ONLY to build the catalogue below and to look an entry up by role. It never reaches an
    # environment read: settings/routes.py asks for a declared EnvVar, and the loader reads that
    # entry's own name.
    return f"{prefix}_{suffix}"


def _route_groups() -> list[Group]:
    out = []
    for row in ROUTE_MATRIX:
        role, prefix = row[0], row[1]
        out.append(Group(
            f"Model route: {role}",
            note=f"The {role} role's provider, model and reliability budget. Every name below is "
                 "supported configuration; leave them unset to run the shipped route.",
            vars=[EnvVar(route_setting_name(prefix, suffix), _route_default(row, suffix),
                         kind=kind, help=hlp)
                  for suffix, kind, hlp in ROUTE_SUFFIXES]))
    return out


@dataclass(frozen=True)
class RemovedFamily:
    #: An anchored pattern for configuration that USED to be accepted under a name built from data.
    #: It exists ONLY to refuse history. It never authorises a live setting: nothing reads a name
    #: matched here, and a test proves no live catalogue entry can match one.
    label: str          # the shape an operator would recognise, e.g. MODEL_PRICE_<PROVIDER>_<MODEL>
    pattern: str        # anchored regex over the whole variable name
    replacement: str    # the live setting that now carries this configuration
    guidance: str

    def matches(self, name: str) -> bool:
        return re.fullmatch(self.pattern, name) is not None


REMOVED_FAMILIES: list[RemovedFamily] = [
    RemovedFamily(
        label="MODEL_PRICE_<PROVIDER>_<MODEL>",
        # NOT MODEL_PRICE_OVERRIDES: the live setting shares the prefix, so the exclusion is part
        # of the pattern rather than a special case applied afterwards.
        pattern=r"MODEL_PRICE_(?!OVERRIDES$).+",
        replacement="MODEL_PRICE_OVERRIDES",
        guidance="one price per record: 'provider:model=in,out,cached', records separated by ';'."),
    RemovedFamily(
        label="MODEL_BUDGET_<DOMAIN>",
        pattern=r"MODEL_BUDGET_.+",
        replacement="MODEL_DOMAIN_BUDGETS",
        guidance="one budget per record: 'provider:account:model=N', records separated by ';'."),
]


def retired_reason(name: str) -> str | None:
    # THE single answer to "is this name retired, and what replaced it?" - exact names first,
    # then the anchored legacy families. Returns None for anything still supported.
    if name in REMOVED:
        return REMOVED[name]
    for fam in REMOVED_FAMILIES:
        if fam.matches(name):
            return (f"was one of the {fam.label} variables, whose NAME carried provider and model "
                    f"data. That form is no longer read. Move it to {fam.replacement}: "
                    f"{fam.guidance}")
    return None


def retired_present(environ) -> list[tuple[str, str]]:
    # Catalogue-derived inspection of the environment for RETIRED configuration only. It resolves
    # no value and authorises nothing: the caller receives names and guidance, never data.
    found: list[tuple[str, str]] = []
    for name in environ:
        reason = retired_reason(name)
        if reason is not None:
            found.append((name, reason))
    return sorted(found)


INVENTORY: list[Group] = [
    Group("LLM: OpenAI (every role)", note="A real key is the one thing you must set for a live job: all six shipped routes resolve to the openai provider.", vars=[
        EnvVar("OPENAI_API_KEY", "", required=True, secret=True, help="real key from platform.openai.com"),
        EnvVar("OPENAI_BASE_URL", "https://api.openai.com/v1", help="override only to reach an OpenAI-compatible gateway"),
    ]),
    Group("LLM: Anthropic (supported, unused by the shipped routes)", note="Selectable per role: set a role's *_PROVIDER=anthropic and *_MODEL=claude-opus-5-5 and this key becomes required. Claude takes no temperature, top_p or top_k (they are dropped, never sent) and cannot turn thinking off; how hard it thinks is the role's *_EFFORT below. Leave the key blank if no role points here.", vars=[
        EnvVar("ANTHROPIC_API_KEY", "", secret=True, help="required only when a route resolves to the anthropic provider; a key from platform.claude.com"),
        EnvVar("ANTHROPIC_BASE_URL", "https://api.anthropic.com", help="override only to reach a proxy in front of the Claude API"),
        EnvVar("ANTHROPIC_FALLBACKS", "default", help="what happens when Claude declines a request on safety grounds: default (the API answers it on the model Anthropic recommends for that kind of refusal, in the same call) or off (the refusal fails the round)"),
        EnvVar("ANTHROPIC_THINKING_DISPLAY", "omitted", exposure="internal", help="omitted (Claude's thinking comes back empty) or summarized (readable summaries feed the live reasoning trace, and also ride in the agents' kept conversation, because thinking must be sent back unchanged)"),
        EnvVar("ENGINEER_THINKING_DISPLAY", "summarized", exposure="internal", help="the AI mesh engineer's (planner route) thinking: summarized (readable summaries the chat shows live as grey lines) or omitted"),
        EnvVar("ANTHROPIC_THINKING_HEADROOM_TOKENS", "16000", kind="int", exposure="internal", help="tokens added to a role's output ceiling on a Claude call, because thinking cannot be turned off and counts against that ceiling; the repair proposer's hard ceiling is never raised"),
        EnvVar("INTAKE_EFFORT", "low", help="how hard Claude thinks for intake: low, medium, high, xhigh or max; read only when intake is served by anthropic"),
        EnvVar("CHAT_EFFORT", "", help="the same for the chat writer (the words the user reads); blank is INTAKE_EFFORT"),
        EnvVar("BUILDER_EFFORT", "high", help="the same for the builder"),
        EnvVar("VISUAL_REVIEWER_EFFORT", "medium", help="the same for the visual reviewer"),
        EnvVar("SEARCH_SUMMARIZER_EFFORT", "low", help="the same for the search summarizer"),
        EnvVar("PLANNER_EFFORT", "high", help="the same for the planner"),
        EnvVar("ENGINEER_TALK_EFFORT", "medium", help="the AI mesh engineer's effort at the start of a session; the first planning, building or judging tool it calls raises the rest of the session to PLANNER_EFFORT (never lowered again: an effort change empties the prompt cache)"),
        EnvVar("PLANNER_CACHE_TTL", "1h", help="how long the planner route's prompt cache is kept: 1h, 5m, or empty for the provider's own (the AI mesh engineer runs on this route; its user reads a mesh for minutes between replies)"),
        EnvVar("SHELL_FIXER_EFFORT", "medium", help="the same for the shell AI fix loop (SHELL_FIXER_PROVIDER=anthropic, SHELL_FIXER_MODEL=claude-opus-5-5)"),
    ]),
    Group("LLM: DeepSeek (supported, unused by the shipped routes)", note="Selectable, not selected: point a role's *_PROVIDER at deepseek and this key becomes required. Leave it blank if none is.", vars=[
        EnvVar("DEEPSEEK_API_KEY", "", secret=True, help="required only when a route resolves to the deepseek provider"),
        EnvVar("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
    ]),
    Group("LLM: DeepInfra (supported, unused by the shipped routes)", note="Selectable, not selected: point a role's *_PROVIDER at deepinfra and this key becomes required. Leave it blank if none is.", vars=[
        EnvVar("DEEPINFRA_API_KEY", "", secret=True, help="required only when a route resolves to the deepinfra provider"),
        EnvVar("DEEPINFRA_BASE_URL", "https://api.deepinfra.com/v1/openai"),
    ]),
    # NOT under a provider heading, though two of these carry a provider's name. Every one is read
    # whichever provider serves the role, so filing them under the vendor they were introduced
    # with would tell an operator that a LIVE setting belongs to a group the shipped routes do not
    # use - and that reading ends with a blanked value and a silently wrong record.
    Group("Agent models and sampling", note="Read whatever provider serves the role. OpenAI's Responses API rejects temperature, top_p and presence_penalty and drops them with a warning; they are still honoured by a route pointed at deepseek or deepinfra, which is why they are not deleted.", vars=[
        EnvVar("DEEPSEEK_MODEL", "gpt-5.6-luna", help="LIVE, and not a DeepSeek setting: it is INTAKE's model, under a name from when intake could only be DeepSeek. It is recorded as intake's capture provenance, so blanking it does not disable anything - it writes an empty model into every job's record. Keep it equal to INTAKE_MODEL, which is what the route actually reads"),
        EnvVar("REVIEWER_MODEL", "gpt-5.6-terra", help="the visual reviewer's model for capture provenance; the route itself reads VISUAL_REVIEWER_MODEL, so keep the two equal"),
        EnvVar("BUILDER_MAX_TOKENS", "16384", help="the builder's output ceiling; sent as max_output_tokens on every Responses call, max_tokens on a chat one. It began as DeepInfra's own per-response cap and is kept as the budget"),
        EnvVar("REVIEWER_MAX_TOKENS", "16384", help="the same ceiling for one review round"),
        # Qwen's recommended Thinking-variant sampling, kept so a route pointed back at DeepInfra
        # still gets it.
        EnvVar("REVIEWER_TEMPERATURE", "0.7", help="reviewer sampling; the value the shipped stack has always run with"),
        EnvVar("REVIEWER_TOP_P", "0.8"),
        EnvVar("REVIEWER_PRESENCE_PENALTY", "1.5"),
    ]),
    Group("Resilience (circuit breaker)", note="A dependency that fails repeatedly trips its breaker and the job fails as a system issue; there are no fallback models that silently degrade mesh quality.", vars=[
        EnvVar("CIRCUIT_FAILURE_THRESHOLD", "5"),
        EnvVar("CIRCUIT_RECOVERY_SECONDS", "30"),
        EnvVar("CIRCUIT_HALF_OPEN_MAX", "1"),
        EnvVar("CELERY_MAX_REDELIVERIES", "3", help="a job that keeps crashing the worker is dead-lettered after this many deliveries"),
        EnvVar("CLAIM_WAIT_SECONDS", "900", kind="int", help="a job whose database will not take its claim yet (full during a redeploy, starting up) waits this long, still queued, before it fails as dependency_down; 0 = fail at once"),
    ]),
    Group("Remote mesh execution", note="The local stack is the control plane; every mesh runs off-box on the Cloud Run mesh job. dev-up and dev-doctor require the values below and refuse to start without them.", vars=[
        EnvVar("GCP_PROJECT_ID", "", required=True, help="the project hosting the Cloud Run mesh job"),
        EnvVar("GCP_REGION", "us-central1"),
        EnvVar("CLOUDRUN_JOB", "", required=True, help="the Cloud Run mesh job to dispatch to"),
        EnvVar("GCP_MESH_BUCKET", "", required=True, help="the GCS bucket workspaces are exchanged through"),
        EnvVar("GOOGLE_ADC_FILE", "./secrets/gcp/application_default_credentials.json", required=True, kind="path", consumer="compose", help="THE canonical location, resolved from the repository root. Obtain your own file with 'gcloud auth application-default login' and move it there; Hexera never creates it. A path, never a credential: never paste the JSON here, and never use someone else's file"),
        EnvVar("OPENFOAM_BASHRC", "/usr/lib/openfoam/openfoam2412/etc/bashrc"),
        EnvVar("OPENFOAM_COMMAND_TIMEOUT", "1500"),
        EnvVar("BUILDER_LOOP_TIMEOUT", "3600", help="must be >= 2 * OPENFOAM_COMMAND_TIMEOUT (validated at startup)"),
    ]),
    Group("Agent round budgets", note="How many PROVIDER ROUNDS one agent invocation may take. Not tool-call budgets: an agent may issue several tool calls inside one round. The defaults are the shipped values; leave them unset unless you have measured a reason.", vars=[
        EnvVar("INTAKE_MAX_ROUNDS", "20", help="rounds per intake conversation turn; must be a positive integer"),
        EnvVar("BUILDER_MAX_ROUNDS", "60", help="rounds for a first build attempt"),
        EnvVar("BUILDER_RETRY_MAX_ROUNDS", "45", help="rounds for a rebuild attempt: shorter, because a retry starts from a reviewed failure"),
        EnvVar("REVIEWER_MAX_ROUNDS", "60", help="rounds for one review invocation"),
    ]),
    Group("PostgreSQL", note="Addresses on this machine: .env is edited on the host. The stack sets the container names its services answer on.", vars=[
        EnvVar("POSTGRES_HOST", "localhost"),
        EnvVar("POSTGRES_PORT", "5432"),
        EnvVar("POSTGRES_DB", "meshpipeline"),
        EnvVar("POSTGRES_USER", "meshpipeline"),
        EnvVar("POSTGRES_PASSWORD", "localdev", secret=True, runtime_default="", help="fine for local dev; set a strong value for production: the code falls back to empty so an unset password fails closed"),
        EnvVar("DATABASE_URL", "", secret=True, help="a managed-Postgres connection string (e.g. Neon). When set it is THE database and the POSTGRES_* parts above are unused"),
    ]),
    Group("Redis (broker + pub/sub)", vars=[
        EnvVar("REDIS_PASSWORD", "", secret=True, consumer="compose", help="set in production and use a credentialed REDIS_URL"),
        EnvVar("REDIS_URL", "redis://localhost:6379/0"),
        EnvVar("REDIS_KEY_PREFIX", "", help="prefix for EVERY Redis key this deployment writes - the Celery broker and results, and also the dead letter queue, inference feed, job event logs, websocket tickets, rate limits, delivery guards and capacity leases, all of which are literal key names shared across deployments otherwise. EMPTY means this deployment owns the instance, which is what shared dev, production and the compose stack are. A personal environment sets it to `dev-<slug>:` because it shares one Memorystore instance with every other one"),
    ]),
    Group("MinIO / S3", vars=[
        EnvVar("MINIO_ENDPOINT", "localhost:9000"),
        EnvVar("MINIO_PUBLIC_ENDPOINT", "localhost:9000", runtime_default="", help="the address a BROWSER reaches the store on. Signed download URLs are signed FOR their host, so this must be the address the user's browser uses, not the one the container dials. Blank = same as MINIO_ENDPOINT"),
        EnvVar("MINIO_ACCESS_KEY", "minioadmin"),
        EnvVar("MINIO_REGION", "us-east-1", help="signed into every URL as part of the SigV4 credential scope, and passed explicitly so the client never makes a GetBucketLocation call to discover it. MinIO's default; change only for a store that reports a different region"),
        EnvVar("MINIO_SECURE", "false", kind="bool", help="reach the object store over TLS. False for the local compose stack, which serves plain HTTP on the same host. A hosted S3-compatible endpoint (Google Cloud Storage through its S3-interoperability API, for one) serves TLS only and refuses a plain-HTTP request"),
        EnvVar("MINIO_SECRET_KEY", "minioadmin", secret=True, help="MinIO's own local default"),
        EnvVar("MINIO_BUCKET", "mesh-artifacts", help="bucket names must be lowercase; an uppercase value is rejected and the stack never becomes ready"),
        EnvVar("MINIO_SIGNED_URL_TTL", "900"),
    ]),
    Group("Web search sub-agent (SearXNG retrieval + DeepSeek distillation)", vars=[
        EnvVar("WEB_SEARCH_ENABLED", "true"),
        EnvVar("WEB_SEARCH_PROVIDER", "searxng"),
        EnvVar("WEB_SEARCH_BASE_URL", "http://localhost:8080"),
    ]),
    Group("Auth / environment", note="ENV=production enforces a non-empty MESH_API_KEY, non-wildcard CORS_ORIGINS, and a set POSTGRES_PASSWORD at startup. USER_TOKEN_SECRET enables signed X-User-Id so identity is not self-asserted.", vars=[
        EnvVar("ENV", "dev"),
        EnvVar("MESH_API_KEY", "", secret=True),
        EnvVar("ADMIN_API_KEY", "", secret=True,
               help="the admin console's CROSS-TENANT read credential for the billing routes; "
                    "blank refuses them outright, and it is deliberately not MESH_API_KEY"),
        EnvVar("USER_TOKEN_SECRET", "", secret=True),
        EnvVar("CORS_ORIGINS", "*"),
        EnvVar("FIREBASE_PROJECT_ID", "",
               help="the Identity Platform project whose ID tokens the console signs in with"),
    ]),
    Group("Product modes", vars=[
        EnvVar("DATA_COLLECTION_ENABLED", "false",
               help="Save redacted run data for training and corpus export. Opt-in (docs/compliance)."),
        EnvVar("PUBLIC_TRACE_MODE", "raw",
               help="Control technical details shown through the UI: safe or raw."),
        EnvVar("ALLOW_PUBLIC_RAW_TRACE", "true",
               help="Required when PUBLIC_TRACE_MODE=raw to prevent accidental disclosure."),
    ]),
    Group("Optional: Langfuse tracing (leave blank to disable)", vars=[
        EnvVar("LANGFUSE_PUBLIC_KEY", ""),
        EnvVar("LANGFUSE_SECRET_KEY", "", secret=True),
        EnvVar("LANGFUSE_HOST", ""),
    ]),
    Group("Geometry check", note="The labelled picture of an upload the user confirms before the intake asks: openings, kind of body, flow direction. Read by the API (whether to scout an upload and serve the result) and the worker (how long the picture-naming model may take).", vars=[
        EnvVar("GEOMETRY_CHECK_ENABLED", "false", kind="bool",
               help="scout every CAD upload on the worker and show the labelled picture to confirm"),
        EnvVar("GEOMETRY_CHECK_VISION_TIMEOUT_S", "60", kind="int", exposure="internal",
               help="seconds the vision naming step may take before the check ships with the code's own names"),
        EnvVar("PART_UNDERSTANDING_ENABLED", "true", kind="bool", exposure="internal",
               help="after the scout, the naming step's vision model looks at a few pictures and stores what the "
                    "part looks like for the chat (once per new file per owner)"),
        EnvVar("PART_UNDERSTANDING_TIMEOUT_S", "60", kind="int", exposure="internal",
               help="seconds that look may take; past it the chat works from the numbers alone"),
    ]),
    Group("Progressive mesh snapshots", note="Whether a mesh that is still running publishes a decimated boundary surface of the mesh-so-far, so the console viewer shows the mesh arriving instead of holding the CAD part. Read on the mesher's side only. With it off, nothing about a mesh run changes. NOT REACHABLE ON ITS OWN: a frame is only read from a serial snappyHexMesh, and every deployed environment meshes with 8 ranks, so this must be paired with MESH_SNAPPY_RANKS=1 (a serial mesh, slower) or it changes nothing at all.", vars=[
        EnvVar("MESH_PROGRESSIVE_SNAPSHOT_ENABLED", "false", kind="bool",
               help="publish one decimated boundary of snappy's castellated phase mid-run; SERIAL runs only, so pin MESH_SNAPPY_RANKS=1 beside it or nothing is published"),
    ]),
    Group("CAD repair", note="Whether a customer's geometry may be MUTATED, and the caps a conservative repair must stay inside. Inspection runs regardless and only ever reads; CAD_REPAIR_ENABLED is the switch that separates looking from changing, and with it off a repair is refused before any kernel call.", vars=[
        EnvVar("CAD_REPAIR_ENABLED", "false", kind="bool",
               help="allow repair attempts to write new geometry; inspection is unaffected"),
        EnvVar("CAD_REPAIR_AUTONOMOUS", "true", kind="bool", exposure="internal",
               help="repair a file in the run when triage can point at the defect, instead of only reporting it"),
        EnvVar("CAD_REPAIR_TIMEOUT_S", "120", kind="float", exposure="internal",
               help="seconds the run waits for a repair before going on without it; the kernel itself cannot be interrupted"),
        EnvVar("CAD_INSPECT_TIMEOUT_S", "60", kind="float", exposure="internal",
               help="seconds inspection may spend on one file before the run goes on without it"),
        EnvVar("CAD_INSPECT_MAX_BYTES", str(128 * 1024 * 1024), kind="int", exposure="internal",
               help="files larger than this are not inspected; an operator looks at them instead"),
        EnvVar("CAD_REPAIR_MAX_DEVIATION_RATIO", "0.001", kind="float", exposure="internal",
               help="largest surface movement a repair may leave, as a fraction of the part diagonal"),
        EnvVar("CAD_REPAIR_MAX_TOLERANCE_MM", "0.1", kind="float", exposure="internal",
               help="largest tolerance in mm a repair may leave on any sub-shape"),
        EnvVar("CAD_REPAIR_ALLOW_FACE_REMOVAL", "false", kind="bool", exposure="internal",
               help="allow a repair to delete faces; defeaturing is an operator judgement, not a conservative pass"),
        EnvVar("CAD_REPAIR_FILL_PLANAR_HOLES", "false", kind="bool", exposure="internal",
               help="close a hole with a flat patch; adds geometry - a loop that pairs with another as the two ends of a through-hole is refused (paired_rim) and left for review"),
        EnvVar("CAD_REPAIR_FILL_NONPLANAR_HOLES", "false", kind="bool", exposure="internal",
               help="close a hole whose rim is not flat with a patch that follows the surrounding curvature; invents geometry the customer never drew, so it needs its own consent beyond the planar fill"),
        EnvVar("CAD_REPAIR_HEAL_SELF_INTERSECTIONS", "false", kind="bool", exposure="internal",
               help="heal self-intersections by rebuilding only the faces the kernel's analysis names, leaving the rest of the shape untouched"),
        EnvVar("CAD_REPAIR_SPLIT_CLOSED_FACES", "false", kind="bool", exposure="internal",
               help="split a closed (periodic) face - a full cylinder, sphere or torus with one seam - in two so gmsh can mesh it; adds faces, moves no surface or volume"),
        EnvVar("CAD_REPAIR_FRAGMENT_BODIES", "false", kind="bool", exposure="internal",
               help="make two touching bodies share their interface faces (a general fuse over the pair) so gmsh's volume mesh is conformal; interpenetrating bodies are declined, moves no volume"),
        EnvVar("CAD_REPAIR_REBUILD_FACE", "false", kind="bool", exposure="internal",
               help="re-trim one face from its own boundary (same surface, MakeFace + ShapeFix_Face) when gmsh reports overlapping facets on it; NOT to be set live on customer jobs until CAD_REPAIR_PACKAGE_REVIEW is live - the reviewer replaces the numeric deviation gate for an op that can move a feature"),
        EnvVar("CAD_REPAIR_CLOSE_WIRE_GAPS", "false", kind="bool", exposure="internal",
               help="close the gaps in one face's wires (ShapeFix_Wire FixConnected at the run's tolerance + FixGaps3d) when gmsh reports an open 1D loop or the kernel a wire gap; MOVES VERTICES, bounded by the tolerance and measured; NOT to be set live on customer jobs until CAD_REPAIR_PACKAGE_REVIEW is live"),
        EnvVar("CAD_REPAIR_MESHABILITY_PASS", "off", exposure="internal",
               help="live: before any author, offer every registered meshability operation (cad/repair/meshability.py) to the mesh findings it claims, through the ordinary try_package; and always return a STEP - the upload's bytes unchanged, labelled passthrough, when nothing is kept. Fails closed: anything but live is off"),
        EnvVar("CAD_REPAIR_ENGINE", "v5", exposure="internal",
               help="which repair engine repair_step_file runs: v5 (CRS v5 defect-class repair, the beta default for every user; v3 runs automatically if v5 fails), v3 (the conservative region-loop repair) or search (CRS v4 alone, cad/repair_v4); strict - any other value refuses startup"),
        EnvVar("CRS_V5_FILE_USD_CAP", "5.0", kind="float", exposure="internal",
               help="CRS v5 model spend cap per file in US dollars (beta: $5), shared by the broader repair's AI, the agent entrants and the description of unknown problems; must not exceed the hard per-file ceiling in cad/repair_v4/proposer.py"),
        EnvVar("CRS_V5_AGENT", "false", kind="bool", exposure="internal",
               help="CRS v5: run the agent entrant tier (model-proposed repairs inside each problem's tournament); off for the beta"),
        EnvVar("CRS_V5_FALLBACK", "true", kind="bool", exposure="internal",
               help="CRS v5: run the broader repair (the v4 AI search from the best state) when the class repairs leave the part unclean"),
        EnvVar("CRS_V5_FILE_WALL_S", "5400", kind="float", exposure="internal",
               help="CRS v5: seconds the whole file may take (read, heal, class repairs, broader repair, delivery); the repair node waits this plus CAD_REPAIR_TIMEOUT_S so the v3 fallback keeps its own clock"),
        EnvVar("CRS_V5_SEARCH_WALL_S", "1800", kind="float", exposure="internal",
               help="CRS v5: seconds of the broader repair's search (the class loop gets limits.CLASS_LOOP_SHARE of it on top), inside CRS_V5_FILE_WALL_S"),
        EnvVar("CRS_V5_FORCE_FAIL", "false", kind="bool", exposure="internal",
               help="verification hook only: the v5 engine raises before reading the file, so the automatic v3 fallback can be proved on a deployed environment; never set in production"),
        EnvVar("CRS_V5_EVENT_LOG", "", exposure="internal",
               help="CRS v5 streaming event log: a file path that gets one JSON line per event (phase, tournament, heat, failure, heartbeat); unset = off"),
        EnvVar("CRS_V5_EVENT_STDOUT", "", exposure="internal",
               help="CRS v5 event log to stdout as well (Cloud Logging picks it up): 1/0; unset = on exactly when CRS_V5_EVENT_LOG is set"),
        EnvVar("CRS_V5_HEARTBEAT_S", "", exposure="internal",
               help="CRS v5 event log heartbeat period in seconds (phase, op, memory of the process and its children); unset = 30, 0 = none"),
        EnvVar("CRS_V5_RUN_ID", "", exposure="internal",
               help="evaluation label stamped on every CRS v5 event (the wave's run id); set by the eval VM run script, never by a deployment"),
        EnvVar("CRS_V5_COMMIT", "", exposure="internal",
               help="evaluation label stamped on every CRS v5 event (the commit under test); set by the eval VM run script"),
        EnvVar("CRS_V5_VM", "", exposure="internal",
               help="evaluation label stamped on every CRS v5 event (the eval VM's name); set by the eval VM run script"),
        EnvVar("CRS_V5_SHARD", "", exposure="internal",
               help="evaluation label stamped on every CRS v5 event (the wave shard); set by the eval VM run script"),
        EnvVar("CRS_V4_PANEL_THREADS", "", exposure="internal",
               help="CRS v4/v5 checker: threads the full four-mesher panel runs its members on (1 = serial); unset = the module default"),
        EnvVar("CAD_REPAIR_V4_DEBUG_RECORD", "", exposure="internal",
               help="developer only: print the v4 kernel's face/solid record fingerprints for one kind:index to stderr while an op runs; never set in production"),
        EnvVar("CAD_REPAIR_V4_GUESS_PAIRS", "", exposure="internal",
               help="CRS v4 search: 1 = build overlap pair rows from combinations at a site whose pairs the kernel could not measure (the pre-B20 behaviour); off by default"),
        EnvVar("CAD_REPAIR_V4_K_PROPOSE", "", exposure="internal",
               help="CRS v4 search: candidates proposed per expansion (a positive integer; unset or anything else keeps 12)"),
        EnvVar("CRS_V4_EARLY_STOP", "", exposure="internal",
               help="CRS v4 search: 1 = stop the search early on a candidate at least as good as every state seen; off by default"),
        EnvVar("HEXERA_TEST_KERNEL_FNS", "false", kind="bool", exposure="internal",
               help="developer/test only: register the v4 kernel-worker test functions (echo, sleep-forever, abort, op_test_write_then_hang) so the worker-pool tests can exercise timeouts and crashes; never set in production"),
        EnvVar("PYTEST_CURRENT_TEST", "", exposure="external", consumer="app",
               help="set by pytest itself for the duration of a test, never by a deployment; the v4 model ledger's for_test constructor refuses to run unless it is non-blank, so the test-only ledger door is shut in production"),
        EnvVar("CAD_REPAIR_V4_RECIPES", "false", kind="bool", exposure="internal", consumer="app",
               help="CRS v4 recipe memory (design 5.10): the search replays op sequences that took similar DEV sites to clean, and shows them to the AI proposer; clean dev files write new ones. Off by default so a dev wave can A/B it; held-out and clean-control files never write"),
        EnvVar("CAD_REPAIR_V4_RECIPES_URI", "", exposure="internal", consumer="app",
               help="where CRS v4 recipe memory lives: gs://bucket/prefix (the eval bucket) or a directory; required when CAD_REPAIR_V4_RECIPES is on"),
        EnvVar("CRS_V4_VERDICT_CACHE_URI", "", exposure="internal", consumer="app",
               help="where the v4 verdict cache lives so it outlives the process and is shared across the worker fleet: gs://bucket/prefix or a directory; unset or blank means one in-memory cache per process (no cross-process hits), and the engine logs a warning once per process when it falls back to that"),
        EnvVar("CAD_REPAIR_RESOLVE_SUB_MESH_GAP", "false", kind="bool", exposure="internal",
               help="split the two faces of a sub-mesh-size gap (faces that do not touch but sit closer than the default mesh's chord sag) along their own iso-curves so gmsh's default surface mesh resolves the wall; moves no surface, declares the measured area/volume noise; never auto-accepted"),
        EnvVar("CAD_REPAIR_FIX_SMALL_FACES", "false", kind="bool", exposure="internal",
               help="sweep away sliver faces left by a Boolean that just missed; every removal is re-measured, declared and refused if undeclared - narrower consent than CAD_REPAIR_ALLOW_FACE_REMOVAL, which waives the face check run-wide"),
        EnvVar("CAD_REPAIR_SLIVER_PRECISION_RATIO", "0.001", kind="float", exposure="internal",
               help="search radius the sliver sweep hands the kernel, as a fraction of the part diagonal; a precision is the radius searched, not the distance moved - measured, a sweep at 0.005 moves area by under 1e-04 of the part - and the caps still judge the result"),
        EnvVar("CAD_REPAIR_MAX_HOLE_SPAN_RATIO", "0.75", kind="float", exposure="internal",
               help="largest patchable hole, as a fraction of the part diagonal; past this it is a missing wall"),
        EnvVar("CAD_REPAIR_MAX_OPS", "6", kind="int", exposure="internal",
               help="operations the repair loop may try in one run, kept or rolled back"),
        EnvVar("CAD_REPAIR_STALL_LIMIT", "2", kind="int", exposure="internal",
               help="consecutive operations that were not kept before the loop gives up"),
        EnvVar("CAD_REPAIR_REGION_ATTEMPTS", "3", kind="int", exposure="internal",
               help="target packages one region may be offered in one run by the region-scoped driver; each is a fresh claim, and the author is told what the earlier attempts did"),
        EnvVar("CAD_REPAIR_MAX_AREA_CHANGE_RATIO", "0.02", kind="float", exposure="internal",
               help="how far surface area may end up from what the operations accounted for, as a fraction of the original"),
        EnvVar("CAD_REPAIR_MAX_VOLUME_CHANGE_RATIO", "0.02", kind="float", exposure="internal",
               help="the same residual for volume; volume that first appears when a shell closes is recorded, not compared"),
        EnvVar("CAD_REPAIR_REVIEW_ENABLED", "false", kind="bool",
               help="put unsure repair defects to an engineer in the console; while off, review mints nothing and no run parks"),
        EnvVar("CAD_REPAIR_REVIEW_SAMPLE_SIZE", "3", kind="int", exposure="internal",
               help="unsure defects one review may put to a model before the rest go to the engineer unexamined"),
        EnvVar("CAD_REPAIR_REVIEW_LLM_CALLS_MAX", "4", kind="int", exposure="internal",
               help="most model calls one review may make across its sample"),
        EnvVar("CAD_REPAIR_REVIEW_LLM_TIMEOUT_S", "20.0", kind="float", exposure="internal",
               help="seconds one review model call may take before its defect goes to the engineer unexamined"),
        EnvVar("CAD_REPAIR_REGION_LOOP", "off", exposure="internal",
               help="which driver repairs a part: off (the operation-at-a-time loop, byte-for-byte the prior behaviour) or live (region-scoped target packages, each proved by a scan scoped to its region, with an unrepairable region queued for a person while the rest ship); anything else reads as off"),
        EnvVar("CAD_REPAIR_MESH_PROBE", "off", exposure="internal",
               help="whether a repair scan also asks gmsh why the part will not mesh: off (byte-for-byte the prior behaviour, the probe never runs) or live (the probe's located mesh failures are appended to every scan the session makes, so an operation can be aimed at one); only the exact string live turns it on, anything else reads as off"),
        EnvVar("CAD_REPAIR_MESH_PROBE_TIMEOUT_S", "60.0", kind="float", exposure="internal",
               help="seconds one mesh probe may take, kept below CAD_REPAIR_TIMEOUT_S; the session gives it the lesser of this and half of what is left before the repair run's deadline, skips it when nothing is left, and gives the run's final whole-shape probe whatever remains"),
        EnvVar("CAD_REPAIR_TOLERANT_PROBE", "off", exposure="internal",
               help="whether a repair run's finishing verdict also records whether the TOLERANT mesher (fTetWild) would eat the part: off (byte-for-byte the prior behaviour, no fTetWild process and no routing key in the report) or live (one coarse, hard-time-capped pass, and only for a part gmsh refused at the volume stage with an overlap); the verdict is recorded only and nothing routes on it; only the exact string live turns it on, anything else reads as off"),
        EnvVar("CAD_REPAIR_TOLERANT_PROBE_TIMEOUT_S", "30.0", kind="float", exposure="internal",
               help="seconds one tolerant (tier 2b) pass may take; the finishing verdict gives it the lesser of this and what is left past the final-probe slack, and skips it when nothing is left - a routing answer in seconds, not a mesh deliverable"),
        EnvVar("CAD_REPAIR_LLM_AUTHOR", "off", exposure="internal",
               help="who authors the region-scoped driver's target packages: off (byte-for-byte the prior behaviour, the rules author), shadow (the rules author drives; the model is asked and its proposal recorded, never executed) or live (the model authors, each package still proved under the same caps, and only with a model router configured); only the exact strings shadow and live turn it on, anything else reads as off"),
        EnvVar("CAD_REPAIR_LLM_AUTHOR_TIMEOUT_S", "20.0", kind="float", exposure="internal",
               help="seconds one model-author call may take before it counts as no proposal for that attempt"),
        EnvVar("CAD_REPAIR_LLM_AUTHOR_CALLS_MAX", "6", kind="int", exposure="internal",
               help="most model-author calls one repair run may make, shadow or live"),
        EnvVar("CAD_REPAIR_ESCALATE_REQUIRES_ATTEMPTS", "off", exposure="internal",
               help="whether an investigation may try an operation on its scratch clone that the delivery path would refuse, and whether the walk puts the regions that actually stop the mesh first: off (byte-for-byte the prior behaviour) or live (the clone's guards drop the review-reserved codes and the paired-rim fill refusal, and regions holding a mesh-located defect are walked first with that defect as their primary target); it moves NO delivery gate - the caps, validity and solid-count checks, the paired-rim and held-for-review guards, the revealed rules, the delivered-STEP keep rule and package review judge a package exactly as today; only the exact string live turns it on, anything else reads as off"),
        EnvVar("CAD_REPAIR_PACKAGE_REVIEW", "off", exposure="internal",
               help="whether a separate model reviews every repair package that passed its predicate before it commits: off (byte-for-byte the prior behaviour, no call) or live (the reviewer reads measured evidence only, the author's intent labelled a claim; a reject or any no-answer undoes the package as a failed predicate does); only the exact string live turns it on, anything else reads as off"),
        EnvVar("CAD_REPAIR_PACKAGE_REVIEW_TIMEOUT_S", "20.0", kind="float", exposure="internal",
               help="seconds one package-review call may take, cut to what is left of the repair run; no answer in time is a reject"),
        EnvVar("CAD_REPAIR_AUTO_ACCEPT", "off", exposure="internal",
               help="whether a small, fully accounted repair package may be accepted without a model reviewer, audited: off (byte-for-byte the prior behaviour, every package that passed its predicate goes to the reviewer) or live (a package whose kept operations move no vertices, discharge nothing by relabelling, reveal nothing new, declare everything that was measured and sit at or under the run's customer deviation threshold is accepted with the reason and the evidence recorded); inert without a customer threshold, and never applied to rebuild_face or close_wire_gaps at any threshold; only the exact string live turns it on, anything else reads as off"),
        EnvVar("CAD_REPAIR_BUDGET_ATTEMPTS", "off", exposure="internal",
               help="whether a region's PACKAGE ALLOWANCE comes from what the part is expected to cost a mesher instead of the one flat CAD_REPAIR_REGION_ATTEMPTS: off (byte-for-byte the prior behaviour, and the report gains no key) or live (the tier is read from the run's first whole-shape scan and the upload's own face and solid counts - cheap 3, standard 6, heavy 10 - and an unknown tier reads as the cheapest); an attempts argument a caller states explicitly still wins, the run's operation allowance, its deadline, each package's own budget and the two-rejections escalation remain the outer bounds, and it is read only by the region-scoped driver; only the exact string live turns it on, anything else reads as off"),
        EnvVar("CAD_REPAIR_INVESTIGATOR", "off", exposure="internal",
               help="whether the region-scoped driver's author is the bounded investigator (a tool loop that looks, measures, probes and edits scratch clones before it concludes): off (byte-for-byte the prior behaviour, the investigator modules are never imported), shadow (an investigation runs beside the driving author and is recorded, executing nothing, and only when the whole of it fits in the time left) or live (the investigation authors the region's target package, still proved under the same caps and still reviewed); only the exact strings shadow and live turn it on, anything else reads as off"),
        EnvVar("CAD_REPAIR_INVESTIGATION_TRACE", "false", kind="bool", exposure="internal",
               help="whether each investigation's redacted, size-capped per-turn trace (tool calls, each edit kept or rolled back with its reason, the conclusion, the budget) and a per-region outcome table saying why no package was produced are added to the repair report, with the trace also written as JSONL beside the job's artifacts; dev diagnostics, off in production; off is byte-for-byte the prior behaviour"),
        EnvVar("CAD_REPAIR_TOURNAMENT", "off", exposure="internal",
               help="whether each region's repair package is chosen by rehearsing up to CAD_REPAIR_TOURNAMENT_K candidate packages on scratch clones and nominating the best: off (byte-for-byte the prior behaviour), shadow (the round runs and is recorded, the driving author's package is returned unchanged) or live (the winner is offered to the real session, still under every cap and still reviewed); anything else reads as off"),
        EnvVar("CAD_REPAIR_TOURNAMENT_K", "1", exposure="internal",
               help="candidates the tournament rehearses per region, clamped to the tournament's own bounds; anything that is not an integer reads as 1, which is today's behaviour"),
        EnvVar("CAD_REPAIR_MEMORY", "off", exposure="internal",
               help="whether region authors may read fingerprint-keyed outcomes of earlier attempts as advice (never an instruction, never a cap waiver): off (byte-for-byte the prior behaviour) or live; only the exact string live turns it on"),
        EnvVar("CAD_REPAIR_REVIEW_OBJECTION", "off", exposure="internal",
               help="whether a rejected package returns the reviewer's MEASURED objection (a field and its measured value, never prose) to the author: off or live; only the exact string live turns it on"),
        EnvVar("CAD_REPAIR_MESH_HANDBACK", "off", exposure="internal",
               help="whether a product-mesher failure hands its failing faces back to repair once and re-meshes on the same machine: off (byte-for-byte the prior behaviour) or live; anything else reads as off"),
        EnvVar("CAD_REPAIR_STANDALONE_JOBS", "off", exposure="internal",
               help="whether an operator may re-dispatch an existing job as a standalone repair job (clean CAD back, no mesher): off (the route answers 409) or live; only the exact string live turns it on"),
        EnvVar("CAD_REPAIR_INVESTIGATOR_CALL_TIMEOUT_S", "20.0", kind="float", exposure="internal",
               help="seconds one investigator model call may take, cut further to what is left of the region's wall and of the run"),
        EnvVar("CAD_REPAIR_INVESTIGATOR_MODEL_CALLS_MAX", "48", kind="int", exposure="internal",
               help="most investigator model calls one repair run may make across every region, shadow or live - a run-wide ceiling above the per-region compute budgets"),
        EnvVar("CAD_REPAIR_INVESTIGATOR_REGION_SHARE", "0.5", kind="float", exposure="internal",
               help="fraction of the time left above the final reserve that one region's investigation may take, so the regions after it still have time to be repaired; the region's compute budget still caps it"),
        EnvVar("CAD_REPAIR_INVESTIGATOR_IMAGES", "off", exposure="internal",
               help="whether the investigator's look tool may carry a rendered image as well as its text observation: off (text-first - an observation plus the review camera's numbers) or live; nothing has ever sent an image on the repair-review route, so this stays off everywhere until the router check passes, and it is deliberately not plumbed through the deploy path"),
        EnvVar("CAD_REPAIR_LLM_PLANNER", "off", exposure="internal",
               help="the model's seat in the repair planner: off (byte-for-byte the prior behaviour, rules only), shadow (asked and recorded, never acted on) or live (its plan acts inside the same caps); anything else reads as off"),
        EnvVar("CAD_REPAIR_LLM_PLANNER_CALLS_MAX", "2", kind="int", exposure="internal",
               help="most planner model calls one repair run may make"),
        EnvVar("CAD_REPAIR_LLM_PLANNER_TIMEOUT_S", "20.0", kind="float", exposure="internal",
               help="seconds one planner model call may take before the rule planner's choice stands"),
        EnvVar("CAD_REPAIR_LLM_PLANNER_MIN_CONFIDENCE", "0.5", kind="float", exposure="internal",
               help="confidence below which the model's plan is not acted on and the rule planner's choice stands"),
    ]),
    Group("Quotas", vars=[
        EnvVar("MAX_JOBS_PER_OWNER", "5"),
        EnvVar("MAX_CONCURRENT_JOBS", "20"),
        EnvVar("SIGNUP_GRANT_CREDITS", "100", kind="int",
               help="credits a newly provisioned organisation is granted once, after its owner's "
                    "address is verified and only once per mailbox; 0 disables it"),
        EnvVar("SIGNUP_GRANT_WITHHELD_DOMAINS", DEFAULT_WITHHELD_DOMAINS,
               help="comma-separated email domains (and their subdomains) whose new accounts are "
                    "provisioned without the free signup grant - disposable-inbox providers"),
        EnvVar("JOB_BASE_CREDITS", "10", kind="int",
               help="credits one SUCCEEDED job costs before its minutes are counted; a failed "
                    "job is never charged"),
        EnvVar("CREDITS_PER_MESH_MINUTE", "1", kind="int",
               help="credits per wall-clock minute between a job's started_at and ended_at, "
                    "rounded up; 0 prices jobs at the base charge alone"),
        EnvVar("CREDIT_GATE_ENABLED", "true", kind="bool",
               help="refuse a new job from a tenant with no paid plan once its balance cannot "
                    "cover one; off only where nobody can buy a plan, never on a public deployment"),
        EnvVar("CONSOLE_SIGNUP_ENABLED", "true", kind="bool",
               help="whether an unknown Identity Platform account may provision itself an "
                    "organisation on first sign-in"),
        EnvVar("RECONCILE_RETRY_DELAY_SECONDS", "300", kind="int",
               help="how long a retryable artifact-reconciliation failure waits before the "
                    "sweep may claim it again"),
        EnvVar("CELERY_WORKER_CONCURRENCY", "2", kind="int", consumer="compose", help="read by docker-compose.yml when it starts the worker, not by the application"),
        EnvVar("GEOMETRY_CHECK_WORKER_CONCURRENCY", "2", kind="int", consumer="compose",
               help="read by docker-compose.yml when it starts the geometry-check worker: how many "
                    "uploads are drawn at once. A further one waits seconds for a slot, never behind "
                    "a mesh job"),
    ]),
    Group("Billing (Stripe)", note="Leave every value blank to run without billing: the routes answer 503 and nothing else changes. The price ids name objects inside ONE Stripe account, so a sandbox, CI and live each carry their own - which is why they are configuration and not constants.", vars=[
        EnvVar("STRIPE_API_KEY", "", secret=True,
               help="a RESTRICTED key (rk_) with customer, subscription, checkout and invoice "
                    "write access - not a secret key (sk_), which can also move money out"),
        EnvVar("STRIPE_WEBHOOK_SECRET", "", secret=True,
               help="whsec_... - proves an inbound webhook is Stripe's; the endpoint refuses "
                    "rather than trusting an unsigned body when this is blank"),
        EnvVar("CONSOLE_BASE_URL", "http://localhost:3000", kind="url",
               help="where Stripe returns the browser after checkout - the console's origin, "
                    "not the API's"),
        EnvVar("STRIPE_PRICE_STARTER", "",
               help="recurring price id for the starter tier's flat fee; blank means the tier "
                    "cannot be bought in this deployment"),
        EnvVar("STRIPE_PRICE_STARTER_OVERAGE", "",
               help="metered price id billed in arrears once the starter allowance is spent"),
        EnvVar("STRIPE_PRICE_TEAM", "",
               help="recurring price id for the team tier's flat fee"),
        EnvVar("STRIPE_PRICE_TEAM_OVERAGE", "",
               help="metered price id billed in arrears once the team allowance is spent"),
        EnvVar("STRIPE_PRICE_EXTRA_CREDITS", "",
               help="one-time price id for an optional extra-credit pack"),
        EnvVar("EXTRA_CREDITS_AMOUNT", "1000", kind="int",
               help="credits granted by one extra-credit pack"),
    ]),
    Group("Postgres connection pool", note="Per process. The API container and the worker each open their own pool against the local database.", vars=[
        EnvVar("DB_POOL_SIZE", "5"),
        EnvVar("DB_MAX_OVERFLOW", "5"),
        EnvVar("DB_POOL_TIMEOUT", "30"),
        EnvVar("DB_POOL_RECYCLE", "1800"),
    ]),
    Group("Logging", vars=[
        EnvVar("LOG_FORMAT", "", help="json emits one JSON object per line; blank is human-readable"),
        EnvVar("LOG_LEVEL", "INFO"),
    ]),
    Group("Distributed tracing (OpenTelemetry): off by default", note="OTEL_TRACES_ENABLED=true plus an endpoint ties an API request, worker job, and each LLM call into one trace. OTEL_TRACES_EXPORTER=console prints spans to stdout for a quick smoke.", vars=[
        EnvVar("OTEL_TRACES_ENABLED", "false", kind="bool", help="set true to export traces"),
        EnvVar("OTEL_TRACES_EXPORTER", "otlp"),
        EnvVar("OTEL_EXPORTER_OTLP_ENDPOINT", "", kind="url", consumer="sdk"),
        EnvVar("OTEL_SERVICE_NAME", "mesh-api"),
    ]),

    Group("Filesystem layout", note="Relative to the process working directory, never to the installed package: an installed distribution must not write into site-packages. The images WORKDIR /srv, so these resolve to /srv/... there and to your checkout on a host.", vars=[
        EnvVar("DATA_ROOT", "./data", kind="path", help="root of the writable data layout"),
        EnvVar("JOBS_DIR", derived="<DATA_ROOT>/jobs", kind="path", help="per-job upload staging"),
        EnvVar("CORPUS_DIR", derived="<DATA_ROOT>/corpus", kind="path", help="written only while collection is on; not swept: remove samples you no longer want"),
        EnvVar("WORKSPACE_BASE", "./workspaces", kind="path", help="engine workspaces for running jobs"),
        EnvVar("STATIC_DIR", "./ui", kind="path", help="the browser client served at /ui; ./ui is your checkout on a host and /srv/ui in the image, because both resolve it from the working directory"),
    ]),

    Group("Request limits", vars=[
        EnvVar("RATE_LIMIT_PER_MINUTE", "240", kind="int", help="per caller: each API key, each signed user, else each client address (from X-Forwarded-For); 0 disables. Job quotas are separate"),
        EnvVar("RATE_LIMIT_GLOBAL_PER_MINUTE", "12000", kind="int", help="safety ceiling for every caller together; 0 disables"),
        EnvVar("RATE_LIMIT_ADDRESS_CEILING_PER_MINUTE", "2400", kind="int", help="safety ceiling per client address for callers that have not proven who they are (unverified keys, anonymous); signed users are exempt; 0 disables"),
        EnvVar("RATE_LIMIT_TRUSTED_PROXY_HOPS", "1", kind="int", help="which X-Forwarded-For entry, counted from the right, is the caller's address: 1 = Cloud Run directly, 2 = a load balancer in front of it"),
        EnvVar("WS_MAX_SESSION_SECONDS", "3000", kind="int", help="close a live socket on our terms before the platform's 60-minute cap; the browser reconnects with its cursor"),
        EnvVar("EVENT_LOG_TTL_SECONDS", "86400", kind="int", help="how long a job's replayable event log outlives its sockets"),
    ]),

    Group("Retention and job lifetime", vars=[
        EnvVar("FAILED_JOB_RETENTION_HOURS", "24", kind="int"),
        EnvVar("UPLOAD_RETENTION_DAYS", "30", kind="int"),
        EnvVar("STALLED_JOB_TIMEOUT_HOURS", "4", kind="int", help="a job with no progress for this long is reaped and failed truthfully"),
        EnvVar("PIPELINE_TOTAL_TIMEOUT_SECONDS", "21600", kind="int", help="one absolute wall-clock ceiling for an ENTIRE job across every attempt, retry and restart"),
    ]),

    Group("Worker lease and fencing", note="A claim is valid for the lease without a heartbeat; the owner heartbeats well inside it, and a takeover is only allowed once the lease has EXPIRED.", vars=[
        EnvVar("WORKER_LEASE_SECONDS", "900", kind="int"),
        EnvVar("WORKER_HEARTBEAT_SECONDS", "60", kind="int", help="must be well under WORKER_LEASE_SECONDS (validated at import)"),
        EnvVar("REQUIRE_DURABLE_CHECKPOINTER", "", kind="bool", help="forced on outside development; leave blank"),
        EnvVar("PIPELINE_BACKEND", "celery", help="which execution backend the run is attributed to"),
        EnvVar("WORKER_WAKE_MINUTES", "8", kind="int", help="how long a worker takes to pick a job up when the fleet is scaled to zero (autoscaler reaction + VM boot + image pull); the console shows 'waiting for a worker to start (about N minutes)' while a job is pending. 0 hides the estimate"),
        EnvVar("WORKER_IDLE_RETIRE_MINUTES", "10", kind="int", help="a fleet worker that has held no job this long removes its own VM from the managed instance group, when the group is larger than the autoscaler recommends and above its floor; the autoscaler only scales out, so a VM running a job is never the one removed. 0 turns it off (then nothing shrinks the group)"),
    ]),

    Group("Safety switches", note="On by default. Each one is a gate that refuses bad geometry or unsafe generated work; turn one off only with a measured reason.", vars=[
        EnvVar("SOLVABILITY_GATE_ENABLED", "true", kind="bool"),
        EnvVar("DOMAIN_EXTENT_GATE_ENABLED", "true", kind="bool"),
        EnvVar("ENGINE_FALLBACK_ENABLED", "true", kind="bool",
               help="when an engine cannot mesh a shape, move the run to the next engine that "
                    "delivers the same approved mesh (never a user-named engine); off = every "
                    "run stays on its first engine and a failure only offers the next one"),
        EnvVar("CAD_FIDELITY_RETRY_ENABLED", "true", kind="bool",
               help="rebuild a sound mesh that is not the part (its boundary off the CAD, part of "
                    "the CAD surface missing, its volume far from the CAD's); off = those misses "
                    "are only said beside the delivered mesh - the numbers are recorded either way"),
        EnvVar("CFD_WRAP_ENABLED", "true", kind="bool",
               help="when every engine failed on a flow case's surface as drawn, mesh a wrapped copy "
                    "of it once (closed, clean, within a measured distance of the CAD; LAD-cfd-5); "
                    "off = such a run ends with no mesh"),
        EnvVar("CFD_WRAP_TIME_S", "7200", kind="int",
               help="the wrap rung's own time: each of its steps starts with at least this many "
                    "seconds ahead of it, whatever the earlier attempts spent (LAD-cfd-5)"),
        EnvVar("CFD_RUN_TIME_CEILING_S", "5400", kind="int", exposure="internal",
               help="the most a whole flow run is held to, every engine and the wrap rung included (TIME-tmp1): the "
                    "run's bound is set from its plan's cells and machine, never past this; each attempt gets a share"),
        EnvVar("BODYFIT_WRAPPED_ATTEMPT_MAX_S", "3600", kind="int",
               help="the most a hex core attempt on a WRAPPED surface may plan to take, on top of its 60% share of "
                    "the job (LAD-cfd-30): a wall whose predicted minutes do not fit steps aside to the other "
                    "meshers; a typed size, a finer detail preference or words asking to wait lift it"),
        EnvVar("MESH_SCRIPT_SCAN_ENABLED", "true", kind="bool"),
        EnvVar("RUN_PYTHON_REQUIRE_SANDBOX", "true", kind="bool", help="refuse to run generated Python outside the seccomp/Landlock jail"),
        EnvVar("CELL_HARD_LIMIT", "8000000", kind="int", help="the cells the STANDARD mesh machine is sized for: a flow plan past it runs on a bigger machine (RUN-9); still the cap for the flow engines not yet on RUN-18"),
        EnvVar("CELL_BUILD_WITHOUT_ASKING", "20000000", kind="int",
               help="snappyHexMesh / cfMesh: the cells a flow mesh is built to without asking (RUN-18) - the part's "
                    "own need up to this; past it the mesh is built to it and the run says the need and what to type"),
        EnvVar("LAYER_CAVEAT_FLOOR_PCT_EXTERNAL", "40", kind="int",
               help="areal prism-layer coverage floor for caveated delivery of external-aero "
                    "snappy meshes; below it a layers-only review FAIL stays a failure"),
        EnvVar("LAYER_CAVEAT_PATCH_MIN_THICKNESS_PCT", "10", kind="int",
               help="per-wall-patch thickness floor for caveated delivery: one effectively "
                    "bare wall patch keeps the failure a failure"),
    ]),

    Group("Shell AI fix", note="The AI tidy of a finished shell mesh (engines/shell_ai_loop.py, AILOOP-11): areas with triangles, knots, size jumps or holes without rings are looked at by the shell_fixer model route, redone one at a time and kept only when they measure and look better. Off by default. When on, shell and surface runs are made on the worker (the mesh job holds no model key).", vars=[
        EnvVar("SHELL_AI_FIX", "off", help="off | on: tidy every finished shell mesh with the AI fix loop before its files are written"),
        EnvVar("SHELL_AI_FIX_MAX_SECONDS", "600", kind="int", help="the most one run's tidy may take, seconds; counted apart from the shell mesh's own time (the run's stop moves out by it)"),
        EnvVar("SHELL_AI_FIX_MAX_CALLS", "60", kind="int", help="the most model calls one run's tidy may make (answers replayed from the decision record are free)"),
    ]),

    Group("FEA local change", note="A change asked at marks on a delivered solid FEA mesh made there, on that mesh (engines/fea_local_rework.py, docs/RULES.md VER-mark24): only the marked area is re-meshed and every other element stays as it was. Off by default; off, every change re-meshes the whole part.", vars=[
        EnvVar("FEA_REGION_OPT", "Relocate3D,,Netgen", exposure="internal", help="the gmsh optimisers, comma-separated, run in turn over a local re-mesh's new elements (engines/gmsh/fea_region_tools; an empty entry is gmsh's default); a lab knob"),
        EnvVar("FEA_REGION_TRACE", "", exposure="internal", help="any value: the local re-mesh's surface pass prints each round's steps to stderr (lab tracing)"),
        EnvVar("FEA_REGION_DEBUG", "", kind="path", exposure="internal", help="a file path: the local re-mesh's fill child saves its input surface there and prints gmsh's log (lab debugging)"),
        EnvVar("FEA_LOCAL_REWORK", "off", help="off | on: a change run whose every note is a mark asking finer, coarser, a size or better shapes re-meshes only the marked area of the delivered solid mesh; anything else, or nothing made there, re-meshes the whole part as before"),
    ]),

    Group("Shell mark change", note="A change asked by marks on a finished shell mesh (engines/shell_mark.py, docs/RULES.md VER-shmark1..4). Off: every change meshes the part again, keeping the finished run's plan and sizing each mark from what stood there. On: a change whose every note is a mark asking finer, coarser, a size or better shapes is made on the finished mesh itself, only round the marks, everything else kept as it was.", vars=[
        EnvVar("SHELL_LOCAL_REWORK", "on", help="on (default) | off: make a mark-only change on the finished shell mesh, only round the marks (VER-shmark7)"),
    ]),

    Group("Verdict", note="Who decides pass, delivered with concerns or fail. Off by default while the measured-limits verdict runs in shadow beside the review-led one; the rules are docs/RULES.md VER-1..4.", vars=[
        EnvVar("VERDICT_BY_LIMITS", "false", kind="bool",
               help="true = only measured quality limits decide the verdict and the AI reviewer "
                    "only adds notes (no rebuild, no bonus attempt, no wrong-problem failure); "
                    "false = shadow: the review-led verdict decides and the limits verdict is "
                    "logged beside it"),
    ]),

    Group("Workspace archive limits", note="Bounds on the workspace archive a remote mesh returns: a decompression bomb, a traversal entry or a runaway member is refused before anything is written.", vars=[
        EnvVar("WORKSPACE_ARCHIVE_MAX_BYTES", "536870912", kind="int", help="compressed archive ceiling"),
        EnvVar("WORKSPACE_ARCHIVE_MAX_ENTRIES", "20000", kind="int"),
        EnvVar("WORKSPACE_ARCHIVE_MAX_TOTAL_BYTES", "4294967296", kind="int", help="cumulative expanded size"),
        EnvVar("WORKSPACE_ARCHIVE_MAX_FILE_BYTES", "1073741824", kind="int", help="any single regular file"),
        EnvVar("WORKSPACE_ARCHIVE_MAX_DEPTH", "40", kind="int"),
        EnvVar("WORKSPACE_ARCHIVE_MAX_PATH_LEN", "1024", kind="int"),
        EnvVar("WORKSPACE_ARCHIVE_MAX_RATIO", "200.0", kind="float", help="uncompressed/compressed ceiling"),
    ]),

    Group("Viewer and dispute", vars=[
        EnvVar("VIEWER_GRID_PX", "2.5", kind="float"),
        EnvVar("VIEWER_FINE_FILL", "8", kind="float"),
        EnvVar("VIEWER_FRAME_FRAC", "0.85", kind="float"),
        EnvVar("VIEWER_FLAG_SPAN_FACTOR", "2.5", kind="float"),
        EnvVar("DISPUTE_MAX_FLAGS", "20", kind="int"),
    ]),

    Group("Provider timeouts and retries", vars=[
        EnvVar("DEEPINFRA_CALL_TIMEOUT", "1800", kind="int"),
        EnvVar("DEEPINFRA_CONNECT_TIMEOUT", "15", kind="int"),
        EnvVar("DEEPINFRA_READ_TIMEOUT", "60", kind="int"),
        EnvVar("DEEPINFRA_WRITE_TIMEOUT", "30", kind="int"),
        EnvVar("MAX_BUILDER_RETRIES", "1", kind="int",
               help="mesh retries after a quality judgement; total build attempts = this + 2 (3 total)"),
        EnvVar("MAX_SNAPPY_ATTEMPTS", "3", kind="int"),
        EnvVar("BUILDER_INFRA_RETRY_MAX", "2", kind="int",
               help="replays of a builder attempt killed by a TRANSIENT system failure; 0 disables"),
        EnvVar("BUILDER_INFRA_RETRY_BACKOFF_S", "90", kind="int",
               help="wait before an infra replay - long enough to outlive a provider brownout"),
        EnvVar("REVIEWER_RERUN_MAX", "2", kind="int",
               help="reviews of an already-validated mesh started again after one ended without a verdict (stalled, out of rounds, renderer or provider down); nothing is rebuilt; per job; 0 disables"),
        EnvVar("REVIEWER_RERUN_BACKOFF_S", "90", kind="int",
               help="wait before a review rerun after a TRANSIENT provider or dependency failure; a stalled review starts again at once"),
    ]),

    Group("Web search sizing", vars=[
        EnvVar("WEB_SEARCH_MAX_RESULTS", "5", kind="int"),
        EnvVar("WEB_SEARCH_TIMEOUT", "20", kind="int"),
        EnvVar("TAVILY_API_KEY", "", secret=True, help="required only when WEB_SEARCH_PROVIDER=tavily"),
    ]),

    Group("Mesh toolchain", vars=[
        EnvVar("VMTK_BIN", "vmtk", help="vmtk runs as an isolated subprocess: its conda VTK cannot coexist with the app's"),
        EnvVar("CCX_BIN", "", kind="path", exposure="internal", help="the CalculiX binary the analysis model's own checks run (engines/model_check: modes, gravity reactions, rigid modes); blank = ccx on the PATH, and with none the checks are skipped and said"),
        EnvVar("CCX_THREADS", "2", kind="int", exposure="internal", help="OpenMP threads of those CalculiX checks (handed to ccx as its own OMP_NUM_THREADS)"),
        EnvVar("BUILDER_AI", "on", exposure="internal", help="on | off: cfMesh, VMTK, gmsh (CFD) and snappy multi-region attempts are built by the builder model, and by the rules plan whenever it gives no mesh (engines/rules_plan.py, AIG-1); off = the rules plan only"),
        EnvVar("FEA_AI", "on", exposure="internal", help="on | off: the FEA builder asks the builder model for its judgement calls (zone priority, small features, the user's budget), which the rules make exact (engines/fea_ai.py); off = the rules' own plan"),
        EnvVar("FEA_MMG", "on", exposure="internal", help="on | off: the FEA quality post-pass (MESH-mmg-1, engines/fea_mmg.py): mmg3d improves the inside of a volume that still holds an element the production limits would note, its surface frozen, kept only when better; off = the gmsh mesh as filled and optimised. Needs mmg3d in the mesh image (skipped, and said, where it is not)"),
        EnvVar("FEA_SHAPE_MEND", "on", exposure="internal", help="on | off: the FEA stretched-element mend (LAD-fea-20, engines/fea_mend.py): an element still past the shape limits after the quality pass is reshaped in place, or set aside and named when the CAD forces it; off = the mesh as the quality pass left it"),
        EnvVar("FEA_SHORT_ALONG", "on", exposure="internal", help="on | off: a narrow CAD face is held against the size planned ALONG it (MESH-24, engines/gmsh/fea_short.py), so a long thin strip near no fine zone still gets elements of its own width; off = the zone box floor alone"),
    ]),

    Group("Repeatability", note="INTERNAL. Same clean file in, same result out (engines/determinism.py, contracts/decision_cache.py). Every native run is stamped with what it ran under (reproducibility.json beside the mesh); every AI decision is keyed by what the model was shown.", vars=[
        EnvVar("MESH_DETERMINISTIC", "true", kind="bool", exposure="internal", help="pin native threads, snappy's MPI ranks and Python's hash order; off = the host decides, as before"),
        EnvVar("MESH_THREADS", "8", kind="int", exposure="internal", help="OpenMP/BLAS/VTK threads of every native run (the Cloud Run mesh job's vCPUs), never the host's core count; a container with a bigger CPU quota (a mesh VM) uses its quota instead, at most 32"),
        EnvVar("MESH_GMSH_THREADS", "", kind="int", exposure="internal", help="an FEA solid's gmsh threads (the HXT volume fill, the optimiser, the curving); blank = every core the job has (production: the fill may differ slightly run to run, MESH-25). 1 = one thread, the same mesh to the byte: tests and sweep tools only. Every other gmsh step is on one thread whatever this says"),
        EnvVar("MESH_CFMESH_THREADS", "", kind="int", exposure="internal", help="cfMesh's OpenMP threads; blank = the machine's (MESH_THREADS, or a mesh VM's CPU quota, at most 32). 1 = strictly serial, the only bit-repeatable cfMesh, at several times the run time"),
        EnvVar("MESH_SNAPPY_RANKS", "", kind="int", exposure="internal", help="snappyHexMesh MPI ranks; blank = the job's CPU quota (at most 64), else MESH_THREADS; memory may still lower it (recorded in the stamp)"),
        EnvVar("AI_DECISION_CACHE", "reuse", exposure="internal", help="off | record | reuse: reuse answers a model round asked before (same step, model, prompt hash, inputs, owner) from its record"),
    ]),

    Group("Error reporting", vars=[
        EnvVar("SENTRY_DSN", "", kind="url", secret=True, help="leave blank to disable"),
    ]),

    # INTERNAL: real, supported, deliberately not in front of an ordinary operator.
    Group("Advanced: model sampling", note="INTERNAL. The shipped values are the ones the pipeline is tuned around; changing them changes mesh quality, not just cost.", vars=[
        EnvVar("BUILDER_TEMPERATURE", "0.3", kind="float", exposure="internal"),
        EnvVar("BUILDER_TOP_P", "0.95", kind="float", exposure="internal"),
        EnvVar("BUILDER_MIN_P", "0.05", kind="float", exposure="internal"),
        EnvVar("INTAKE_TEMPERATURE", "1.0", kind="float", exposure="internal"),
        EnvVar("INTAKE_MIN_P", "0.05", kind="float", exposure="internal"),
        EnvVar("INTAKE_MAX_TOKENS", "2048", kind="int", exposure="internal"),
        EnvVar("INTAKE_BRIEF_MAX_TOKENS", "12000", kind="int", exposure="internal",
               help="answer allowance of one section of the brief reader; a cut-off answer is read again in halves"),
        EnvVar("CHAT_PROVIDER", "", help="which provider writes the chat's replies (the words the user reads); blank is INTAKE_PROVIDER. The readers that decide what a message sets stay on the intake route"),
        EnvVar("CHAT_MODEL", "", help="the model that writes the chat's replies; blank is INTAKE_MODEL"),
        EnvVar("CHAT_MAX_TOKENS", "", kind="int", exposure="internal", help="answer allowance of one chat reply; blank is INTAKE_MAX_TOKENS"),
        EnvVar("PLANNER_TEMPERATURE", "0.3", kind="float", exposure="internal"),
        EnvVar("PLANNER_TOP_P", "0.95", kind="float", exposure="internal"),
        EnvVar("PLANNER_MIN_P", "0.05", kind="float", exposure="internal"),
        EnvVar("PLANNER_MAX_TOKENS", "16384", kind="int", exposure="internal"),
        EnvVar("REVIEWER_TOP_K", "20", kind="int", exposure="internal"),
        EnvVar("SEARCH_SUMMARIZER_TEMPERATURE", "0.2", kind="float", exposure="internal"),
        EnvVar("SEARCH_SUMMARIZER_MAX_TOKENS", "700", kind="int", exposure="internal"),
    ]),

    Group("Advanced: per-role budgets", note="INTERNAL. Child budgets are each capped at the pipeline's remaining time; raising one cannot exceed PIPELINE_TOTAL_TIMEOUT_SECONDS.", vars=[
        EnvVar("BUILDER_TOTAL_TIMEOUT_SECONDS", "9000", kind="int", exposure="internal"),
        EnvVar("BUILDER_AUTO_SUBMIT_AFTER", "2", kind="int", exposure="internal"),
        EnvVar("BUILDER_NULL_CHOICES_SLEEP", "15", kind="int", exposure="internal"),
        EnvVar("REVIEWER_TOTAL_TIMEOUT_SECONDS", "1800", kind="int", exposure="internal"),
        EnvVar("PLANNER_TOTAL_TIMEOUT_SECONDS", "1800", kind="int", exposure="internal"),
        EnvVar("MAX_TOOL_OUTPUT_CHARS", "16000", kind="int", exposure="internal", help="context-blowup guard on any single builder tool result"),
        EnvVar("MODEL_DEFAULT_CONCURRENCY_BUDGET", "8", kind="int", exposure="internal"),
        EnvVar("INTAKE_GREETING_ON_UPLOAD", "true", kind="bool", exposure="internal"),
    ]),

    # INTERNAL: the snappy engine's thin-feature layer policy (engines/snappy/layer_policy.py).
    Group("Advanced: snappy thin-feature layer policy", note="INTERNAL. Geometry-adaptive local prism layers: the classifier measures local thickness/sharpness on the tessellated surface and locally reduces layer counts at thin/razor features instead of letting one global count fold cells or collapse everywhere.", vars=[
        EnvVar("SNAPPY_THIN_LAYER_POLICY", "true", kind="bool", exposure="internal", help="master switch for the thin-feature classifier and its local layer policy"),
        EnvVar("SNAPPY_THIN_AREA_FLOOR", "0.002", kind="float", exposure="internal", help="act only when thin+razor classes cover at least this wetted-area fraction"),
        EnvVar("SNAPPY_RAZOR_CELL_FACTOR", "1.0", kind="float", exposure="internal", help="razor threshold: locally thinner than this many wall cells"),
        EnvVar("SNAPPY_THIN_STACK_FACTOR", "2.0", kind="float", exposure="internal", help="thin threshold: locally thinner than this many two-sided prism stacks"),
        EnvVar("SNAPPY_SEAL_CAVITIES", "true", kind="bool", exposure="internal", help="external flow: keep out of the mesh any space inside the body that the far field reaches only through gaps narrower than two wall cells (snappy closes the gap on the leak path)"),
    ]),

    # EXTERNAL: nobody edits these in .env; a platform or a library supplies them.
    Group("Platform-supplied", note="EXTERNAL. Declared so the catalogue accounts for every name the code reads, but set by Cloud Run, Compose, the dispatcher or a library: not by editing .env.", vars=[
        EnvVar("CLOUD_RUN_EXECUTION", "", exposure="external", consumer="app", help="injected by Cloud Run; the execution this process belongs to"),
        EnvVar("MESH_SOURCE_TREE", "", exposure="external", consumer="app", help="baked into the mesh image at build time (Dockerfile ARG): the git tree it was built from, recorded in every mesh's reproducibility stamp"),
        EnvVar("PIPELINE_EXECUTION_ID", derived="<CLOUD_RUN_EXECUTION>", exposure="external", consumer="app", help="the backend execution identity, falling back to the Cloud Run injection"),
        EnvVar("GOOGLE_APPLICATION_CREDENTIALS", "", kind="path", exposure="external", consumer="app", help="Compose mounts GOOGLE_ADC_FILE here and points google-auth at it"),
        EnvVar("PROMETHEUS_MULTIPROC_DIR", "", kind="path", exposure="external", consumer="app", help="prometheus_client's own variable; set by the worker entrypoint"),
        EnvVar("ALEMBIC_CONFIG", "", kind="path", exposure="external", consumer="app", help="alembic's own variable; the migration wrapper honours it when set"),
        EnvVar("HEXERA_SHELL_RUN_CAP", "", kind="float", exposure="external", consumer="app", help="set by the FEA driver / the surface run for one shell or surface run (engines/gmsh/shell_adapter.py run_following), never in .env: the most that run can be given, in seconds since the epoch; a shell mesh priced past its usual limit is given its price up to this (SHMESH-21e). Unset = no cap but the price"),
        EnvVar("HEXERA_SHELL_RUN_END", "", kind="float", exposure="external", consumer="app", help="set by the FEA driver for one shell-mesh run (engines/fea_driver.py shell_pass), never in .env: when that run is stopped, in seconds since the epoch; the shell mesh starts no pass that cannot finish before it (SHMESH-31g). Unset = the shell mesh's own limit only"),
        EnvVar("HEXERA_SHELL_REREAD", "", exposure="external", consumer="app", help="set to 1 by the shell extraction's warm process (cad/midsurface.py run_warm), never in .env: that process keeps a part's extraction stages to answer a second reading of the same part. Unset = nothing kept"),
    ]),
    Group("Advanced: shell route", note="INTERNAL. Lab and support switches of the shell route, read where the work is done (each process reads its own); the shipped behaviour needs none of them set.", vars=[
        EnvVar("HEXERA_SHELL_WORKERS", "", kind="int", exposure="internal", consumer="app", help="the children the shell extraction (cad/fork_map.py workers) and the shell mesh's per-part steps (engines/gmsh/shell_by_part.py workers) share their pieces among; 0 or 1 = none, every piece made in one process. Unset = from the CPUs and memory the container allows"),
        EnvVar("HEXERA_SHELL_MEMORY_MB", "", kind="float", exposure="internal", consumer="app", help="the memory, MB, a shell extraction may plan its children in, for a machine whose own files cannot say it (a sandbox with no readable cgroup; cad/fork_map.py limits). Unset = the cgroup's limit; with none readable, no children"),
        EnvVar("HEXERA_SHELL_CACHE", "", kind="path", exposure="internal", consumer="app", help="the folder the shell extraction keeps its finished mid-surfaces in (cad/shell_cache.py cache_dir); 'off' = no cache (the unit tests' setting). Unset = ~/.cache/hexera/shell"),
        EnvVar("HEXERA_SHELL_BRIDGES", "1", exposure="internal", consumer="app", help="0/off turns the mid-surface junction bridges off for a run (cad/two_skins.py, lab and support only). 1 = on"),
        EnvVar("HEXERA_SHELL_SNAP", "1", exposure="internal", consumer="app", help="0/off turns the mid-surface's near-coincident seam snap off for a run (cad/two_skins.py SNAP, lab and support only). 1 = on"),
        EnvVar("HEXERA_SHELL_SLIVERS", "1", exposure="internal", consumer="app", help="0/off turns the shell mesh's sliver absorb off for a run (engines/gmsh/shell_join.py SHMESH-151, lab and support only). 1 = on"),
    ]),
    Group("Inference overrides", note="Two structured settings, each one declared name. They replace the MODEL_PRICE_<PROVIDER>_<MODEL> and MODEL_BUDGET_<DOMAIN> namespaces, where the variable NAME was built from provider and model data: so the supported surface was unlistable and a typo was indistinguishable from an unsupported setting.", vars=[
        EnvVar("MODEL_PRICE_OVERRIDES", "", help=(
            "per-1M-token prices for models whose published price the shipped table does not carry. "
            "Schema: 'provider:model=in,out,cached' separated by ';'. The provider must be one this "
            "product supports; prices must be finite and non-negative. Example: "
            "'deepinfra:Qwen/Qwen3-VL-235B-A22B-Thinking=0.20,0.88,0.11'")),
        EnvVar("MODEL_DOMAIN_BUDGETS", "", help=(
            "concurrency budget per quota domain, overriding the routes' own. Schema: "
            "'provider:account:model=N' separated by ';'. The provider must be one this product "
            "supports and N a positive whole number.")),
    ]),
    *_route_groups(),
]

_HEADER = """\
# Responsibility: List every supported setting with its default, as the template .env is created from.
# Boundaries: generated from the settings inventory: a name absent from it is not a setting.

# Hexera Platform example configuration
#
# THIS FILE IS THE TEMPLATE, NOT YOUR CONFIGURATION. `make setup` copies it to .env when you have
# no .env yet, and leaves an existing one untouched. Edit .env; never edit this file by hand.
#
# Then set the keys marked REQUIRED. .env is gitignored and is the only file the application
# reads.
#
# A shell variable beats .env, and .env beats the default shown here.
#
# WHAT THIS FILE CONTAINS: every setting a developer or operator is expected to turn. It is NOT
# the whole catalogue. src/meshpipeline/settings/inventory.py also declares advanced controls
# deliberately kept out of this template, and variables supplied by the platform or a library
# rather than by editing .env: each one carrying the reason it is not here. That module is the
# complete list; this file is the part meant for you. Refresh after a settings change:
#
#     .venv/bin/python -m meshpipeline.settings.inventory > .env.example
"""


def all_vars() -> list[EnvVar]:
    return [v for g in INVENTORY for v in g.vars]


def template_vars() -> list[EnvVar]:
    # Exactly what .env.example carries. Membership is decided by the entry's own exposure, so a
    # setting cannot leave the template without that being written down beside it.
    return [v for v in all_vars() if v.exposure == "template"]


def resolve_default(name: str, lookup) -> str:
    # THE one place a derived default becomes a value. `lookup` answers with the RESOLVED value of
    # another declared setting, so <DATA_ROOT>/jobs follows a DATA_ROOT the operator overrode
    # instead of silently re-deriving from the shipped default.
    var = get(name)
    if not var.derived:
        return var.default
    out = var.derived
    for other in all_vars():
        token = f"<{other.name}>"
        if token in out:
            out = out.replace(token, lookup(other.name))
    if "<" in out and ">" in out:
        raise KeyError(f"{name}: derived default {var.derived!r} names a setting that is not declared")
    return out


def get(name: str) -> EnvVar:
    for v in all_vars():
        if v.name == name:
            return v
    raise KeyError(name)


def default_of(name: str) -> str:
    return get(name).default


def required_names() -> list[str]:
    return [v.name for v in all_vars() if v.required]


def render_env() -> str:
    import textwrap

    out: list[str] = [_HEADER]
    for g in INVENTORY:
        shown = [v for v in g.vars if v.exposure == "template"]
        if not shown:
            continue                      # a wholly internal/external group is not an empty heading
        out.append("")
        out.append(f"# {g.title}")
        if g.note:
            out.extend(textwrap.wrap(g.note, 94, initial_indent="# ", subsequent_indent="# "))
        for v in shown:
            note = (f"REQUIRED - {v.help}" if v.required and v.help else
                    "REQUIRED" if v.required else v.help)
            if v.derived:
                # The RELATIONSHIP is the documentation; leaving the value blank keeps a
                # machine-specific absolute path out of the template while still naming the key.
                note = (note + " - " if note else "") + f"defaults to {v.derived}"
            if note:
                out.extend(textwrap.wrap(note, 94, initial_indent="# ", subsequent_indent="#   "))
            out.append(f"{v.name}={v.default}")
    return "\n".join(out) + "\n"


#: Markers around the generated block in docs/reference/configuration.md. The prose outside them is
#: hand-written and stays that way; the roster between them is derived, so a setting cannot be
#: added to the product and quietly stay undocumented.
REFERENCE_BEGIN = "<!-- BEGIN GENERATED SETTINGS ROSTER -->"
REFERENCE_END = "<!-- END GENERATED SETTINGS ROSTER -->"
DEVENV_BEGIN = "<!-- BEGIN GENERATED DEVELOPMENT ENVIRONMENTS -->"
DEVENV_END = "<!-- END GENERATED DEVELOPMENT ENVIRONMENTS -->"
REMOVED_BEGIN = "<!-- BEGIN GENERATED REMOVED SETTINGS -->"
REMOVED_END = "<!-- END GENERATED REMOVED SETTINGS -->"


def render_reference() -> str:
    # Names, where they are exposed, and who reads them. Deliberately NOT defaults or prose: those
    # belong to the hand-written sections, and duplicating them here would recreate the drift this
    # roster exists to end.
    rows = ["| Setting | Exposure | Read by | Secret |", "|---|---|---|---|"]
    for g in INVENTORY:
        for v in sorted(g.vars, key=lambda x: x.name):
            rows.append(f"| `{v.name}` | {v.exposure} | {v.consumer} | {'yes' if v.secret else ''} |")
    body = "\n".join([
        REFERENCE_BEGIN,
        "",
        "<!-- Regenerate: python -m meshpipeline.settings.inventory --reference -->",
        "",
        f"Every supported setting ({len(all_vars())} entries). `template` settings are the ones "
        "`.env.example` carries; `internal` are advanced controls deliberately kept out of it; "
        "`external` are supplied by the platform or a library rather than by editing `.env`.",
        "",
        *rows,
        "",
        REFERENCE_END,
    ])
    return body


def replace_block(text: str, begin: str, end: str, block: str) -> str:
    # Replaces EXACTLY the marked region. A missing or duplicated marker raises rather than
    # guessing, so a generator can never rewrite prose it does not own.
    if text.count(begin) != 1 or text.count(end) != 1:
        raise ValueError(f"expected exactly one {begin} and one {end}")
    i, j = text.index(begin), text.index(end) + len(end)
    if j <= i:
        raise ValueError(f"{end} appears before {begin}")
    return text[:i] + block + text[j:]


def render_dev_environments() -> str:
    # Rendered from the policy authority itself, so the document cannot list a development name
    # the classifier does not exempt (or miss one it does).
    from meshpipeline.settings.policy import _AUTH_OPTIONAL_ENVS
    names = " ".join(f"`{n}`" for n in sorted(_AUTH_OPTIONAL_ENVS))
    return "\n".join([DEVENV_BEGIN, "", names, "", DEVENV_END])


def render_removed_reference() -> str:
    # The retired surface, rendered from the same authority startup refuses with. No count is
    # written into the prose: a number in a sentence is the thing that goes stale.
    rows = ["| Retired | Refused at startup | Replacement | Why |", "|---|---|---|---|"]
    for name in sorted(REMOVED):
        rows.append(f"| `{name}` | yes | see guidance | {REMOVED[name]} |")
    for fam in sorted(REMOVED_FAMILIES, key=lambda f: f.label):
        rows.append(f"| `{fam.label}` (any such name) | yes | `{fam.replacement}` | "
                    f"the variable NAME carried provider and model data; {fam.guidance} |")
    return "\n".join([
        REMOVED_BEGIN,
        "",
        "<!-- Regenerate: python -m meshpipeline.settings.inventory --removed -->",
        "",
        "Setting one of these makes the process refuse to start, naming the variable and its "
        "replacement. The configured value is never echoed, because it may be a credential.",
        "",
        *rows,
        "",
        REMOVED_END,
    ])


def _main(argv: list[str]) -> int:
    args = argv[1:]
    if "--required" in args:
        print("\n".join(required_names()))
        return 0
    if "--reference" in args:
        print(render_reference())
        return 0
    if "--removed" in args:
        print(render_removed_reference())
        return 0
    if "--dev-environments" in args:
        print(render_dev_environments())
        return 0
    sys.stdout.write(render_env())
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))
