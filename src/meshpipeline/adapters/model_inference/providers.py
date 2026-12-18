# Responsibility: Resolve a route target to its provider client, and classify that provider's errors.
# Boundaries: selection and classification; the call itself belongs to the router.
from __future__ import annotations

import logging
import sys

from meshpipeline.contracts.model_routing import FailureCategory, RouteTarget

logger = logging.getLogger(__name__)


def client_for(target: RouteTarget):
    if target.provider == "deepinfra":
        from meshpipeline.adapters.model_inference.deepinfra import get_deepinfra_client
        return get_deepinfra_client()
    if target.provider == "deepseek":
        from meshpipeline.adapters.model_inference.deepseek import get_deepseek_client
        return get_deepseek_client()
    if target.provider == "openai":
        from meshpipeline.adapters.model_inference.openai_api import get_openai_client
        return get_openai_client()
    if target.provider == "anthropic":
        from meshpipeline.adapters.model_inference.anthropic_api import get_anthropic_client
        return get_anthropic_client()
    raise ValueError(
        f"no adapter for provider {target.provider!r} (route target {target.label}). "
        "Configured providers: anthropic, deepinfra, deepseek, openai.")


async def ready(target: RouteTarget) -> None:
    """Awaited before a call's client_for: what loading `target`'s provider costs is paid off the event loop."""
    if target.provider == "anthropic":
        from meshpipeline.adapters.model_inference.anthropic_api import loaded
        await loaded()


def load_sdks() -> None:
    """Load the routed providers' SDKs now, in a thread of a process that will need them. Never raises."""
    try:
        from meshpipeline.adapters.model_inference.routes import enabled_llm_providers
        if "anthropic" in enabled_llm_providers():
            from meshpipeline.adapters.model_inference.anthropic_api import load
            load()
    except Exception:  # noqa: BLE001 - the first call loads it, and says what is wrong
        logger.warning("model SDK: not loaded ahead of the first call", exc_info=True)


#: OpenAI 429 error codes that mean "pay or raise the limit", not "slow down".
_QUOTA_429_CODES = ("insufficient_quota", "billing_hard_limit_reached")


#: Anthropic error codes / types that mean "pay or raise the limit", not "slow down".
_ANTHROPIC_SPEND_CODES = ("enforced_spend_limit_reached",)


def _classify_anthropic(exc: BaseException) -> FailureCategory | None:
    """The anthropic SDK's typed errors, most specific first. None = not an anthropic error.

    Every status subclass IS an APIStatusError, and every 5xx subclass IS an InternalServerError,
    so the order below is load-bearing: OverloadedError (529) before InternalServerError, the
    timeout before the connection error it subclasses, every 4xx subclass before the bare
    APIStatusError branch that reads what is left."""
    # Read from sys.modules, not imported: an anthropic exception can only exist if the SDK was
    # already loaded, and a deployment that never routes to anthropic never pays for the import.
    anthropic = sys.modules.get("anthropic")
    if anthropic is None or not isinstance(exc, anthropic.APIError):
        return None

    status = getattr(exc, "status_code", None)
    err_type = str(getattr(exc, "type", "") or "")
    err_code = str(getattr(exc, "error_code", "") or "")
    text = str(exc)

 # never failover: ours, not theirs
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        return FailureCategory.AUTH
    if isinstance(exc, anthropic.PaymentRequiredError) or err_type == "billing_error":
        return FailureCategory.INSUFFICIENT_BALANCE
    if isinstance(exc, anthropic.RateLimitError):
        # A 429 that is a workspace/organisation SPEND cap is a balance problem no wait fixes.
        if err_code in _ANTHROPIC_SPEND_CODES or any(c in text for c in _ANTHROPIC_SPEND_CODES):
            return FailureCategory.INSUFFICIENT_BALANCE
        return FailureCategory.RATE_LIMIT
 # transient: the provider is having a bad moment
    if isinstance(exc, anthropic.OverloadedError):
        return FailureCategory.OVERLOAD
    if isinstance(exc, (anthropic.GatewayTimeoutError, anthropic.RequestTimeoutError)):
        return FailureCategory.TIMEOUT
    if isinstance(exc, anthropic.InternalServerError):
        return FailureCategory.SERVICE_UNAVAILABLE
    if isinstance(exc, anthropic.APITimeoutError):          # before APIConnectionError: a subclass
        return FailureCategory.TIMEOUT
    if isinstance(exc, anthropic.APIConnectionError):
        return FailureCategory.CONNECTION
    if isinstance(exc, (anthropic.BadRequestError, anthropic.NotFoundError,
                        anthropic.ContentTooLargeError, anthropic.UnprocessableEntityError,
                        anthropic.ConflictError, anthropic.PreconditionFailedError,
                        anthropic.RequestHeaderFieldsTooLargeError)):
        # A 404 is a model id that does not exist on this account, a configuration defect; as on
        # the openai branch it is not failed over (see the NotFoundError note there).
        if "credit balance" in text.lower():
            return FailureCategory.INSUFFICIENT_BALANCE
        return FailureCategory.INVALID_REQUEST
    if isinstance(exc, anthropic.APIStatusError):
        # What is left: an error the API sent INSIDE an accepted (HTTP 200) stream - the SDK
        # raises it as a bare APIStatusError carrying the status of the response that was already
        # streaming - and status codes the SDK has no subclass for. Branch on the error's own type.
        if err_type == "overloaded_error" or status == 529:
            return FailureCategory.OVERLOAD
        if err_type == "rate_limit_error" or status == 429:
            return FailureCategory.RATE_LIMIT
        if err_type in ("invalid_request_error", "not_found_error", "request_too_large") or (
                isinstance(status, int) and 400 <= status < 500 and status != 408):
            return FailureCategory.INVALID_REQUEST
        logger.warning("anthropic stream/status error (%s, type=%s, status=%s): %s",
                       type(exc).__name__, err_type or "-", status, text[:300])
        return FailureCategory.SERVICE_UNAVAILABLE
    # A bare APIError (the SDK's own "stream ended unexpectedly" and friends): provider weather,
    # exactly as the openai branch reads its bare APIError.
    logger.warning("anthropic provider broke its own stream (%s): %s", type(exc).__name__,
                   text[:300])
    return FailureCategory.SERVICE_UNAVAILABLE


def classify(exc: BaseException) -> FailureCategory:
    anthropic_category = _classify_anthropic(exc)
    if anthropic_category is not None:
        return anthropic_category

    try:
        import openai
    except ImportError:
        openai = None  # type: ignore[assignment]

    if openai is not None:
 # never failover: ours, not theirs
        if isinstance(exc, openai.AuthenticationError):
            return FailureCategory.AUTH
        if isinstance(exc, openai.PermissionDeniedError):
            return FailureCategory.AUTH
        if isinstance(exc, openai.BadRequestError):
            # 400s carry both "your JSON is wrong" and "insufficient balance", depending on the
            # provider. Balance is not a transient provider fault either, so both stay here.
            text = str(exc).lower()
            if "balance" in text or "quota" in text or "credit" in text:
                return FailureCategory.INSUFFICIENT_BALANCE
            return FailureCategory.INVALID_REQUEST
        if isinstance(exc, openai.NotFoundError):
            # A model id that does not exist is a configuration defect; a model that is
            # temporarily withdrawn is not. We cannot tell them apart from a 404, so we take the
            # conservative reading: do NOT fail over, surface the misconfiguration.
            return FailureCategory.INVALID_REQUEST
        # 402 Payment Required is how DeepSeek answers an exhausted account. The SDK has no
        # subclass for it, so it arrives as a bare APIStatusError and used to fall all the way
        # through to APPLICATION_DEFECT below - logging "unclassified APIStatusError" and making
        # an unpaid bill look like a bug in this product. Checked after every specific subclass
        # above (each of which IS an APIStatusError) so this can only catch what they do not.
        if isinstance(exc, openai.APIStatusError) and getattr(exc, "status_code", None) == 402:
            return FailureCategory.INSUFFICIENT_BALANCE
 # transient: the provider is having a bad moment
        if isinstance(exc, openai.RateLimitError):
            # A 429 is also how OpenAI says the account is out of quota or past its hard spend limit. Retrying
            # cannot fix either (the rate-limit guide stops retrying on exactly these codes), so they are a balance
            # problem, terminal, never a rate limit to wait out.
            if getattr(exc, "code", None) in _QUOTA_429_CODES or any(c in str(exc) for c in _QUOTA_429_CODES):
                return FailureCategory.INSUFFICIENT_BALANCE
            return FailureCategory.RATE_LIMIT
        if isinstance(exc, openai.APITimeoutError):
            return FailureCategory.TIMEOUT
        if isinstance(exc, openai.APIConnectionError):
            return FailureCategory.CONNECTION
        if isinstance(exc, openai.InternalServerError):
            return FailureCategory.SERVICE_UNAVAILABLE
        # THE PROVIDER BROKE ITS OWN STREAM. A bare APIError - not a status error, not a
        # connection error - is what the SDK raises when a response it had already begun
        # streaming carries an error event or ends mid-way ("An error occurred during
        # streaming"). The request was accepted (HTTP 200, first chunk received) and the provider
        # failed after that: provider weather, retryable and failover-eligible, exactly like a
        # 5xx. Left to fall through to APPLICATION_DEFECT below it ended the job on the spot -
        # nine shapes of the full cfMesh sweep and the first console run on dev, each with a
        # valid mesh already built and one model call away from delivery.
        if type(exc) is openai.APIError:
            # Say WHAT the provider sent. Two console runs and nine sweep shapes died on this
            # path with nothing in the log but the type name; the text is the only evidence of
            # whether the provider is unwell or refusing something about the request.
            logger.warning("provider broke its own stream (%s): %s", type(exc).__name__,
                           str(exc)[:300])
            return FailureCategory.SERVICE_UNAVAILABLE

    if isinstance(exc, (TimeoutError,)):
        return FailureCategory.TIMEOUT
    name = type(exc).__name__
    if any(k in name for k in ("Timeout",)):
        return FailureCategory.TIMEOUT
    if any(k in name for k in ("ConnectError", "ConnectionError", "RemoteProtocol")):
        return FailureCategory.CONNECTION
    # Unknown exceptions are APPLICATION DEFECTS, not provider weather. Defaulting the unknown
    # to a transient category would make every bug in this product failover-eligible.
    logger.warning("model call raised an unclassified %s (%s) - treating as an application "
                   "defect (no failover)", name, str(exc)[:200])
    return FailureCategory.APPLICATION_DEFECT
