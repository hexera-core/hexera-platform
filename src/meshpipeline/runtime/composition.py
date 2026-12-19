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


def _enqueue_geometry_naming(**kwargs) -> None:
    from meshpipeline.adapters.pipeline_execution.celery import name_geometry
    from meshpipeline.application.geometry_check import naming_task_limits
    # the naming's own limits, plus the FEA sizing that runs after the stage is shown (PLAN-fea-22)
    soft, hard = naming_task_limits(str(kwargs.get("session_id") or ""))
    name_geometry.apply_async(kwargs=kwargs, task_id=f"geometry-naming-{kwargs.get('session_id', '')}",
                              soft_time_limit=soft, time_limit=hard)


def _enqueue_part_words(**kwargs) -> None:
    from meshpipeline.adapters.pipeline_execution.celery import read_part_words
    # one task per session and reading: the same notes queued twice run once
    read_part_words.apply_async(kwargs=kwargs,
                                task_id=f"part-words-{kwargs.get('session_id', '')}-{kwargs.get('key', '')}")


def _enqueue_engineer_talk(**kwargs) -> None:
    from meshpipeline.adapters.pipeline_execution.celery import engineer_talk
    from meshpipeline.adapters.pipeline_execution.talk_order import join, talk_task_id
    session_id, key = str(kwargs.get("session_id") or ""), str(kwargs.get("key") or "")
    # its place among this conversation's own messages, taken before a worker can see it (talk_order)
    join(session_id, key)
    # one task per message (its key): the same message queued twice runs once
    engineer_talk.apply_async(kwargs=kwargs,
                              task_id=talk_task_id(session_id, key))


def _enqueue_wall_measure(**kwargs) -> None:
    from meshpipeline.adapters.pipeline_execution.celery import measure_walls
    measure_walls.apply_async(kwargs=kwargs, task_id=f"measure-walls-{kwargs.get('session_id', '')}")


def _enqueue_engineer_preread(**kwargs) -> None:
    from meshpipeline.adapters.pipeline_execution.celery import engineer_preread
    # one task per session and upload: the same part checked again is read again under the same id
    engineer_preread.apply_async(kwargs=kwargs, task_id=f"engineer-preread-{kwargs.get('session_id', '')}-"
                                                        f"{str(kwargs.get('sha') or '')[:12]}")


def _enqueue_shell_check(**kwargs) -> None:
    from meshpipeline.adapters.pipeline_execution.celery import shell_check_geometry
    from meshpipeline.application.shell_check import SHELL_CHECK_LIMIT_S
    # SHSTAGE-2: the extraction's own limit (a child process) plus room to store what it wrote
    shell_check_geometry.apply_async(kwargs=kwargs, task_id=f"geometry-shell-{kwargs.get('session_id', '')}",
                                     soft_time_limit=SHELL_CHECK_LIMIT_S + 120, time_limit=SHELL_CHECK_LIMIT_S + 180)


def _enqueue_sizing_watch(**kwargs) -> None:
    from meshpipeline.adapters.pipeline_execution.celery import watch_fea_sizing
    # TIME-21: the next look at a sizing on a VM, `countdown` seconds from now (held by the worker that takes it, not
    # by a pool slot, until then)
    countdown = int(kwargs.pop("countdown", 0) or 0)
    watch_fea_sizing.apply_async(kwargs=kwargs, countdown=countdown)


def _enqueue_study_view(**kwargs) -> None:
    from meshpipeline.adapters.pipeline_execution.celery import ask_study_build_view
    # a family or study build's 3D view made from its kept mesh (application/build_mesh.ask_remake)
    ask_study_build_view(**kwargs)


def _route_model(step: str) -> str:
    """The model a step's route asks (the decision cache keys by it: a new model is a new key)."""
    if step == "builder":
        from meshpipeline.agents.builder.settings import BUILDER_ROUTE as route
    elif step == "planner":
        from meshpipeline.engines.snappy.settings import PLANNER_ROUTE as route
    elif step in ("intake", "repair_review"):
        # the repair review rides the intake route (adapters/model_inference/router.py)
        from meshpipeline.agents.intake.settings import INTAKE_ROUTE as route
    elif step == "reviewer":
        from meshpipeline.agents.reviewer.settings import VISUAL_REVIEWER_ROUTE as route
    elif step == "shell_fixer":
        from meshpipeline.engines.shell_ai_settings import SHELL_FIXER_ROUTE as route
    elif step == "chat":
        # CHAT-llm7: the chat writer's role (the intake route unless CHAT_MODEL / CHAT_PROVIDER say otherwise)
        from meshpipeline.agents.intake.settings import chat_route
        route = chat_route()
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
    # THE CHAT'S PUSH (contracts/chat_push): the engineer's status lines and "reply ready", live to the page
    from meshpipeline.adapters.event_stream.redis import RedisChatListener, publish_chat
    from meshpipeline.contracts import chat_push
    chat_push.set_chat_push(publish_chat, RedisChatListener)
    object_storage.set_object_store(build_object_store())
    # a store that cannot write "only if nothing is there" is said loudly now (the engineer's mid-run messages refuse
    # it rather than fall back to a check then a write); the health check says it too
    import logging as _logging
    object_storage.say_if_no_atomic_create(_logging.getLogger("meshpipeline.runtime.composition"))
    # THE CRS REPAIR STORES' gs:// PORT (contracts/gcs_buckets.py): the verdict cache when
    # CRS_V4_VERDICT_CACHE_URI names a bucket. Binding opens nothing; a store asks for a bucket only when used.
    from meshpipeline.adapters.mesh_execution.gcs_exchange import bind_gcs_buckets
    bind_gcs_buckets()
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
    geometry_check.set_part_words_enqueuer(_enqueue_part_words)
    geometry_check.set_shell_check_enqueuer(_enqueue_shell_check)
    geometry_check.set_engineer_talk_enqueuer(_enqueue_engineer_talk)
    geometry_check.set_engineer_preread_enqueuer(_enqueue_engineer_preread)
    geometry_check.set_wall_measure_enqueuer(_enqueue_wall_measure)
    # TIME-21: a big FEA sizing on a VM of its own (the big-machine route), and the watch that brings it back
    from meshpipeline.adapters.mesh_execution.fea_sizing_vm import VmSizing
    from meshpipeline.contracts import fea_sizing_remote
    fea_sizing_remote.set_sizing_remote(VmSizing())
    fea_sizing_remote.set_watch_enqueuer(_enqueue_sizing_watch)
    # a family or study build whose worker kept no 3D view has it made from its kept mesh on the first read
    from meshpipeline.application import build_mesh
    build_mesh.use_remaker(_enqueue_study_view)
    # where a waiting check stands in its queue, for the console's line ("queued behind 2 other checks")
    from meshpipeline.adapters.pipeline_execution.geometry_running import queue_state as _geometry_queue_state
    geometry_check.set_queue_reader(_geometry_queue_state)
    # NOTE-17: the face map the check kept, for a run to re-check the faces the user picked (cad/face_map)
    from meshpipeline.application.face_pick import current as _face_map_of
    geometry_check.set_face_map_reader(_face_map_of)
    mesh_execution.set_mesh_executor(build_mesh_executor())
    # BIG RESULTS STAY IN THE EXCHANGE BUCKET (RUN-7): delivery streams them from there. Only a
    # remote run keeps a file, so a local stack never calls these.
    from meshpipeline.adapters.mesh_execution.gcs_exchange import kept_deleter, kept_reader
    from meshpipeline.contracts import kept_objects
    kept_objects.set_kept_objects(kept_reader, kept_deleter)
    # THE PRE-FLIGHT: the written case is held to the approved patches before any mesher starts,
    # so a name the case does not carry costs seconds and an internal error naming it - never a
    # whole run that ends as "quality".
    from meshpipeline.engines.case_contract import launch_check
    mesh_execution.set_launch_check(launch_check)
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
    # THE RUN LOG (contracts/run_log.py): one ordered stream per job - worker lifecycle, graph nodes, mesh
    # launches and every CRS agent step - for the admin console's run log view, live and after the run.
    from meshpipeline.adapters.run_log.redis import RedisRunLogStore
    from meshpipeline.contracts import run_log
    run_log.set_run_log_store(RedisRunLogStore())
    ws_ticket.set_ws_ticket_store(RedisWsTicketStore())
    # Model-call admission sits in front of EVERY model call (routing.execute -> acquire), so
    # a process that composes adapters without it fails on its first Intake/Builder/Reviewer
    # turn with "no capacity controller configured". Redis-backed like the capabilities above:
    # admission has to be shared across API and worker processes, which an in-process
    # controller cannot do. The adapter opens the configured client itself, lazily.
    model_capacity.set_capacity_controller(RedisCapacityController())

    install_pipeline_launcher()
