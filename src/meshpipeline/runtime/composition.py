# Responsibility: Bind every declared contract to the concrete adapter this deployment is configured for.
# Boundaries: THE composition root: the one place a Protocol meets an implementation.
from __future__ import annotations

import meshpipeline.settings.providers as provcfg
from meshpipeline.contracts.mesh_execution import MeshExecutor
from meshpipeline.contracts.pipeline_execution import PipelineLauncher, set_pipeline_launcher


def build_pipeline_launcher() -> PipelineLauncher:
    import types

    name = provcfg.PIPELINE_BACKEND
    # Lazy per-backend import (only the selected adapter is loaded); the module is bound to a
    # single annotated variable so the branches don't rebind an imported name.
    backend: types.ModuleType
    if name == "celery":
        from meshpipeline.adapters.pipeline_execution import celery
        backend = celery
    elif name == "deferred":
        from meshpipeline.adapters.pipeline_execution import deferred
        backend = deferred
    else:
        raise ValueError(
            f"unknown PIPELINE_BACKEND {name!r} (expected celery|deferred)")
    return backend


def install_pipeline_launcher() -> None:
    set_pipeline_launcher(build_pipeline_launcher())


def build_mesh_executor() -> MeshExecutor:
    # The provider executor, behind the submission authority. The authority is what makes a
    # same-generation replay reuse an accepted submission instead of starting a second mesh run,
    # so nothing may reach the provider except through it.
    from meshpipeline.adapters.mesh_execution.cloud_run_client import CloudRunMeshExecutor
    from meshpipeline.application.native_submission import ClaimingMeshExecutor
    return ClaimingMeshExecutor(CloudRunMeshExecutor())


def _enqueue_training_export(job_id: str, state: dict, *, created_at=None, ended_at=None) -> None:
    from meshpipeline.adapters.pipeline_execution.maintenance_tasks import export_conversation_sample
    export_conversation_sample.apply_async(
        args=[job_id, state],
        kwargs={"created_at": created_at, "ended_at": ended_at},
        queue="training_export",
    )


def _enqueue_geometry_scout(**kwargs) -> None:
    from meshpipeline.adapters.pipeline_execution.celery import scout_geometry
    from meshpipeline.application.geometry_check import RETRY_SCOUT, step_limits
    # THE LIMITS SIZED TO THE FILE (application/geometry_check.step_limits): the same numbers the
    # pending marker carries, so the worker and the API's time box hold the check to one limit
    soft, hard = step_limits(RETRY_SCOUT, (kwargs.get("source") or {}).get("size_bytes"))
    scout_geometry.apply_async(kwargs=kwargs, task_id=f"geometry-check-{kwargs.get('session_id', '')}",
                               soft_time_limit=soft, time_limit=hard)


def _enqueue_geometry_naming(*, after_s: float = 0.0, **kwargs) -> None:
    from meshpipeline.adapters.pipeline_execution.celery import name_geometry
    from meshpipeline.application.geometry_check import naming_limits_for
    soft, hard = naming_limits_for(str(kwargs.get("session_id") or ""))
    # `after_s` IS THE QUEUE'S WAIT, NOT THE TASK'S: a countdown message is handed to the consumer's
    # ETA timer with `qos.increment_eventually()` and never to the pool (celery 5.4.0,
    # celery/worker/strategy.py), so a naming waiting for the scout occupies neither of the two
    # geometry slots nor the worker's one reservation. It is popped off the kwargs because what is
    # left is the naming's own arguments, splatted into `run_geometry_naming` by the task.
    #
    # A NON-POSITIVE WAIT IS NO WAIT: `countdown=0` and `countdown=None` are the same message to
    # celery, so this expression cannot throttle anything and must not be read as if it did. The
    # throttle that matters is the application's - `_hand_the_naming_back` refuses to republish at
    # all when NAMING_POLL_S is not positive, because an uncounted republish loop would hold a slot
    # continuously, which is the defect the hand-back exists to end, amplified.
    name_geometry.apply_async(kwargs=kwargs, task_id=f"geometry-naming-{kwargs.get('session_id', '')}",
                              countdown=(float(after_s) if float(after_s) > 0 else None),
                              soft_time_limit=soft, time_limit=hard)


def _route_model(step: str) -> str:
    """The model a step's route asks (the decision cache keys by it: a new model is a new key)."""
    if step == "builder":
        from meshpipeline.agents.builder.settings import BUILDER_ROUTE as route
    elif step == "planner":
        from meshpipeline.engines.snappy.settings import PLANNER_ROUTE as route
    elif step == "intake":
        from meshpipeline.agents.intake.settings import INTAKE_ROUTE as route
    elif step == "reviewer":
        from meshpipeline.agents.reviewer.settings import VISUAL_REVIEWER_ROUTE as route
    else:
        return ""
    return f"{route.primary.provider}:{route.primary.model}"


def install_adapters() -> None:
    from meshpipeline.adapters.dead_letter.redis import RedisDeadLetterSink
    from meshpipeline.adapters.delivery_guard.redis import RedisDeliveryGuard
    from meshpipeline.adapters.event_stream.redis import JobPublisher, RedisEventSubscription
    from meshpipeline.adapters.firebase_token.identity_platform import (
        verify as verify_identity_platform_token,
    )
    from meshpipeline.adapters.inference_telemetry.redis import RedisInferenceTelemetrySink
    from meshpipeline.adapters.mesh_timing.redis import RedisMeshTimingStore
    from meshpipeline.adapters.model_capacity.redis import RedisCapacityController
    from meshpipeline.adapters.model_inference import router
    from meshpipeline.adapters.object_storage.factory import build_object_store
    from meshpipeline.adapters.rate_limit.redis import RedisRateLimitStore
    from meshpipeline.adapters.search.factory import build_web_search_provider
    from meshpipeline.adapters.stripe_billing import build_billing_gateway
    from meshpipeline.adapters.ws_ticket.redis import RedisWsTicketStore
    from meshpipeline.contracts import (
        billing,
        dead_letter,
        delivery_guard,
        event_stream,
        firebase_token,
        geometry_check,
        inference_telemetry,
        mesh_execution,
        mesh_timing,
        model_capacity,
        model_inference,
        object_storage,
        rate_limit,
        search,
        training_export,
        ws_ticket,
    )

    # REPEATABLE AI STEPS (contracts/decision_cache.py): every model round is keyed by what the
    # model is shown and its answer kept, so the same file gets the same decisions
    from meshpipeline.contracts.decision_cache import CachingModelRouter
    model_inference.set_model_router(CachingModelRouter(router, model_of=_route_model))
    event_stream.set_publisher_factory(JobPublisher)
    event_stream.set_subscription_factory(RedisEventSubscription)
    object_storage.set_object_store(build_object_store())
    search.set_web_search_provider(build_web_search_provider())
    # BILLING IS OPTIONAL, and it is the only capability here that is. Every other port has a local
    # implementation that works with no credential; charging money has none, so a deployment with no
    # provider key binds NOTHING and the accessor raises BillingUnavailable, which the routes turn
    # into a 503. That is the ordinary state of a developer checkout, of CI, and of a self-hosted
    # install that does not charge - so it must not stop the process from starting.
    try:
        billing.set_billing_gateway(build_billing_gateway())
    except billing.BillingUnavailable:
        billing.set_billing_gateway(None)
    training_export.set_export_enqueuer(_enqueue_training_export)
    geometry_check.set_scout_enqueuer(_enqueue_geometry_scout)
    geometry_check.set_naming_enqueuer(_enqueue_geometry_naming)
    mesh_execution.set_mesh_executor(build_mesh_executor())
    # THE PRE-FLIGHT: the written case is held to the approved patches before any mesher starts,
    # so a name the case does not carry costs seconds and an internal error naming it - never a
    # whole run that ends as "quality".
    # ...AND NO IDENTICAL RE-RUNS, for every engine rather than only the model-led ones. The
    # builder's `run_mesh` tool has asked this since job d20ad762, but an engine with a
    # deterministic driver never passes through that tool: on the Corintis plate, 2026-11-12,
    # attempts 2 and 3 handed the mesher byte for byte the case attempt 1 had already run, for
    # 80 minutes and two n2-highmem-32 hours that could not have come out differently.
    from meshpipeline.agents.builder import rerun_guard
    from meshpipeline.engines.case_contract import launch_check

    def _before_any_mesher_starts(workspace, engine: str):
        return launch_check(workspace, engine) or rerun_guard.before_launch(workspace, engine)

    mesh_execution.set_launch_check(_before_any_mesher_starts)
    mesh_execution.set_run_recorder(rerun_guard.after_run)
    # Console sign-in. The product knows only `contracts.firebase_token.verify`; which identity
    # provider is behind it - and therefore which certificate endpoint and which claim
    # vocabulary - is settled here, once.
    firebase_token.set_token_verifier(verify_identity_platform_token)

    # The narrow Redis-backed capabilities. Each is its own port: a capability can move off
    # Redis (or off a shared Redis) on its own, without touching the others or the callers.
    delivery_guard.set_delivery_guard(RedisDeliveryGuard())
    rate_limit.set_rate_limit_store(RedisRateLimitStore())
    dead_letter.set_dead_letter_sink(RedisDeadLetterSink())
    mesh_timing.set_mesh_timing_store(RedisMeshTimingStore())
    # The router builds a fully costed InferenceCall for EVERY model call, and with no sink bound
    # the contract's recorder returns immediately and discards each one. Pricing is measured
    # resource cost, so an unbound sink is lost revenue, not a missing graph.
    inference_telemetry.set_inference_telemetry(RedisInferenceTelemetrySink())
    ws_ticket.set_ws_ticket_store(RedisWsTicketStore())
    # Model-call admission sits in front of EVERY model call (routing.execute -> acquire), so
    # a process that composes adapters without it fails on its first Intake/Builder/Reviewer
    # turn with "no capacity controller configured". Redis-backed like the capabilities above:
    # admission has to be shared across API and worker processes, which an in-process
    # controller cannot do. The adapter opens the configured client itself, lazily.
    model_capacity.set_capacity_controller(RedisCapacityController())

    install_pipeline_launcher()
