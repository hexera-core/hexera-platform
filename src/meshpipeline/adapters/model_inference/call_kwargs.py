# Responsibility: Turn a role's neutral sampling intent into the parameters ONE provider accepts.
# Owns: the per-role SamplingSpec, and the per-provider translation of it.
# Boundaries: parameter shape only - it chooses no model, makes no call, and decides no retry.
# Collaborates with: router.py, which calls it once per attempt against the resolved target.

# WHY THIS EXISTS. The per-role kwargs used to be module-level dicts in deepinfra.py and
# deepseek.py, built at import from role settings. Both providers speak the OpenAI wire format,
# so one dict per role was enough. It stops being enough the moment a route can point somewhere
# else: OpenAI rejects `min_p` and `top_k` as unknown parameters, and Anthropic rejects
# `temperature`, `top_p` and `top_k` outright (400) because depth there is an `effort` setting,
# not a sampler. A dict frozen at import cannot express that, so the translation moves here and
# happens per TARGET.
from __future__ import annotations

from dataclasses import dataclass

from meshpipeline.contracts.model_routing import RouteTarget

_THINKING_OFF = {"thinking": {"type": "disabled"}}


@dataclass(frozen=True)
class SamplingSpec:
    """A role's sampling INTENT, in no provider's vocabulary.

    Every sampling field is optional because "this role does not express an opinion" and "this
    role wants 0.0" are different statements, and only the first may be dropped from a request.
    """

    max_tokens: int
    temperature: float | None = None
    top_p: float | None = None
    min_p: float | None = None
    top_k: int | None = None
    presence_penalty: float | None = None
    stream: bool = False
    thinking_off: bool = False
    #: names the static prefix of a request so a provider that supports it can route repeat calls to
    #: the same prompt cache (OpenAI's `prompt_cache_key`). "" = not asked for.
    cache_key: str = ""
    #: how hard a provider that takes an effort level should think ("low" .. "max"). Only the
    #: anthropic protocol reads it (output_config.effort); "" = the protocol's own choice.
    effort: str = ""
    #: how long a provider with a prompt cache keeps this role's prefix ("1h"; "" = the provider's own, 5 minutes on
    #: anthropic). The mesh engineer's user reads a mesh for minutes between replies (live run 3, 15 Dec: a reply after
    #: 640 s read nothing back and wrote 120,661 tokens again); only the anthropic protocol reads it.
    cache_ttl: str = ""
    #: max_tokens is a HARD ceiling the caller has reserved spend against (the repair proposer), so
    #: no protocol may add headroom to it. False = the ceiling sizes the reply, and a protocol whose
    #: thinking counts against it (anthropic) may add room for that thinking.
    hard_max_tokens: bool = False
    #: whether this role's thinking comes back as readable summaries ("summarized") or empty ("omitted"); "" = the
    #: provider's setting for every role. Only the anthropic protocol reads it.
    thinking_display: str = ""


def spec_for(role: str) -> SamplingSpec:
    # Imported lazily and inside the function: the role settings modules pull in the agents'
    # config trees, exactly as routes._collect() does for the same reason.
    import meshpipeline.agents.builder.settings as bcfg
    import meshpipeline.agents.intake.settings as icfg
    import meshpipeline.agents.reviewer.settings as rcfg
    import meshpipeline.engines.snappy.settings as pcfg
    import meshpipeline.settings.providers as provcfg

    if role == "builder":
        return SamplingSpec(max_tokens=bcfg.BUILDER_MAX_TOKENS,
                            temperature=bcfg.BUILDER_TEMPERATURE,
                            top_p=bcfg.BUILDER_TOP_P, min_p=bcfg.BUILDER_MIN_P, stream=True,
                            effort=provcfg.BUILDER_EFFORT)
    if role == "planner":
        return SamplingSpec(max_tokens=pcfg.PLANNER_MAX_TOKENS,
                            temperature=pcfg.PLANNER_TEMPERATURE,
                            top_p=pcfg.PLANNER_TOP_P, min_p=pcfg.PLANNER_MIN_P, stream=True,
                            effort=provcfg.PLANNER_EFFORT, cache_ttl=provcfg.PLANNER_CACHE_TTL,
                            thinking_display=provcfg.ENGINEER_THINKING_DISPLAY)
    if role == "visual_reviewer":
        # temperature 0.7 / top_p 0.8 / top_k 20 are Qwen's OWN recommended parameters for the
        # Thinking variant, not tuning this project arrived at. Changing them needs a source.
        return SamplingSpec(max_tokens=rcfg.REVIEWER_MAX_TOKENS,
                            temperature=rcfg.REVIEWER_TEMPERATURE,
                            top_p=rcfg.REVIEWER_TOP_P, top_k=rcfg.REVIEWER_TOP_K,
                            presence_penalty=rcfg.REVIEWER_PRESENCE_PENALTY, stream=True,
                            effort=provcfg.VISUAL_REVIEWER_EFFORT)
    if role == "intake":
        # DeepSeek's API ACCEPTS min_p, but whether its backend actually applies it is
        # provider-dependent (DeepInfra definitely does), so sending it is deliberate, not proven.
        return SamplingSpec(max_tokens=icfg.INTAKE_MAX_TOKENS,
                            temperature=icfg.INTAKE_TEMPERATURE,
                            min_p=icfg.INTAKE_MIN_P, thinking_off=True,
                            effort=provcfg.INTAKE_EFFORT)
    if role == "summarizer":
        # Reading provcfg rather than the role's own settings module is not an oversight:
        # agent_tools.shared.settings defines SUMMARIZER_TEMPERATURE/SUMMARIZER_MAX_TOKENS from
        # the SAME env names, so the two can never diverge and neither is the "real" one.
        return SamplingSpec(max_tokens=provcfg.SEARCH_SUMMARIZER_MAX_TOKENS,
                            temperature=provcfg.SEARCH_SUMMARIZER_TEMPERATURE,
                            thinking_off=True, effort=provcfg.SEARCH_SUMMARIZER_EFFORT)
    if role == "shell_fixer":
        # AILOOP-11: the shell AI fix loop asks what the visual reviewer asks (pictures, one tool call), so it
        # samples as the reviewer does; how hard Claude thinks is its own
        return SamplingSpec(max_tokens=rcfg.REVIEWER_MAX_TOKENS,
                            temperature=rcfg.REVIEWER_TEMPERATURE,
                            top_p=rcfg.REVIEWER_TOP_P, top_k=rcfg.REVIEWER_TOP_K,
                            presence_penalty=rcfg.REVIEWER_PRESENCE_PENALTY, stream=True,
                            effort=provcfg.SHELL_FIXER_EFFORT)
    raise KeyError(
        f"no sampling spec for role {role!r}; roles that have one: "
        "['builder', 'intake', 'planner', 'shell_fixer', 'summarizer', 'visual_reviewer']")


def _openai_wire(target: RouteTarget, spec: SamplingSpec) -> dict:
    """DeepInfra and DeepSeek: the OpenAI chat-completions shape, with vendor sampling
    extensions carried in extra_body because they are not top-level OpenAI fields."""
    kw: dict = {"model": target.model}
    if spec.temperature is not None:
        kw["temperature"] = spec.temperature
    kw["max_tokens"] = spec.max_tokens
    if spec.top_p is not None:
        kw["top_p"] = spec.top_p
    if spec.presence_penalty is not None:
        kw["presence_penalty"] = spec.presence_penalty

    extra: dict = {}
    if spec.thinking_off:
        extra.update(_THINKING_OFF)
    if spec.min_p is not None:
        extra["min_p"] = spec.min_p
    if spec.top_k is not None:
        extra["top_k"] = spec.top_k

    if spec.stream:
        kw["stream"] = True
        kw["stream_options"] = {"include_usage": True}
    if extra:
        kw["extra_body"] = extra
    return kw


# `openai` is DELIBERATELY ABSENT from _BUILDERS. It used to map to `_openai_native`, a
# parameter-only translation written before the Responses API's shape was known - and it guessed
# wrong (design doc §1): OpenAI does not take a chat-completions-shaped kwargs dict at all, it
# takes a differently-structured Responses request (system prompt as top-level `instructions`,
# `max_output_tokens` not `max_tokens`, tools flattened, no `stream_options`). That translation
# now lives in protocols/responses_request.py:build_request, called by protocols/responses.py
# per attempt exactly as ChatCompletions calls kwargs_for() - so `openai` never reaches this
# function at all. Leaving a second, half-right builder here would invite someone to call it.
_BUILDERS = {
    "deepinfra": _openai_wire,
    "deepseek": _openai_wire,
}


def kwargs_for(target: RouteTarget, spec: SamplingSpec) -> dict:
    try:
        build = _BUILDERS[target.provider]
    except KeyError:
        raise KeyError(
            f"no call-kwargs builder for provider {target.provider!r}; providers that have "
            f"one: {sorted(_BUILDERS)}") from None
    return build(target, spec)
