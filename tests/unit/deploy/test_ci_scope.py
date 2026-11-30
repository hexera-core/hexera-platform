# Responsibility: Verify CI path scoping keeps cheap changes off expensive lanes.
# Boundaries: it tests the path classifier only; the workflow remains responsible for diffing.
from __future__ import annotations

from devtools.quality.ci_scope import classify


def test_unknown_scope_runs_everything():
    scope = classify([])

    assert scope.docs_only is False
    assert scope.full_ci is True
    assert scope.run_python is True
    assert scope.run_images is True
    assert scope.run_web is True


def test_documentation_only_skips_language_lanes():
    scope = classify(["docs/development/overview.md", "README.md"])

    assert scope.docs_only is True
    assert scope.full_ci is True
    assert scope.run_python is False
    assert scope.run_images is False
    assert scope.run_web is False


def test_web_workspace_change_runs_only_web_lane():
    scope = classify(["apps/console/src/page.tsx", "packages/hexera-api-client/src/index.ts"])

    assert scope.docs_only is False
    assert scope.full_ci is True
    assert scope.run_python is False
    assert scope.run_images is False
    assert scope.run_web is True


def test_console_static_copy_keeps_python_contracts_on_main():
    scope = classify(["apps/console/public/static/js/render/geometry_form.js"], event_name="push")

    assert scope.full_ci is True
    assert scope.run_python is True
    assert scope.run_web is True


def test_unit_test_only_change_skips_image_and_integration_lanes():
    scope = classify(["tests/unit/api/test_chat.py"])

    assert scope.docs_only is False
    assert scope.full_ci is True
    assert scope.run_python is True
    assert scope.run_images is False
    assert scope.run_web is False


def test_runtime_python_change_runs_python_and_image_lanes():
    scope = classify(["src/meshpipeline/runtime/api_server.py"])

    assert scope.docs_only is False
    assert scope.full_ci is True
    assert scope.run_python is True
    assert scope.run_images is True
    assert scope.run_web is False


def test_image_build_inputs_run_image_lanes():
    for path in (
        "Makefile",
        "deploy/verify_install.py",
        "deploy/docker/entrypoint.sh",
    ):
        scope = classify([path])

        assert scope.run_images is True, path


def test_migration_config_runs_image_lanes():
    assert classify(["alembic.ini"]).run_images is True


def test_integration_sharder_runs_image_lanes():
    for path in ("devtools/quality/shard_tests.py", "devtools/quality/test_durations.json"):
        assert classify([path]).run_images is True, path


def test_container_manifests_keep_repository_contracts():
    for path in ("Dockerfile", "docker-compose.yml"):
        scope = classify([path], event_name="pull_request")

        assert scope.run_python is True, path
        assert scope.run_images is True, path


def test_integration_and_native_tests_keep_python_signal_on_pull_requests():
    for path in ("tests/integration/test_graph_runtime.py", "tests/native/test_native_cad_repair.py"):
        scope = classify([path], event_name="pull_request")

        assert scope.full_ci is False, path
        assert scope.run_python is True, path
        assert scope.run_images is True, path


def test_mixed_python_and_web_change_runs_both_without_docs_only():
    scope = classify(["src/meshpipeline/settings/runtime.py", "apps/admin-console/src/app.tsx"])

    assert scope.docs_only is False
    assert scope.full_ci is True
    assert scope.run_python is True
    assert scope.run_images is True
    assert scope.run_web is True


def test_pull_request_scope_is_not_full_ci():
    scope = classify(["src/meshpipeline/runtime/api_server.py"], event_name="pull_request")

    assert scope.full_ci is False
    assert scope.run_python is True
    assert scope.run_images is True


def test_repair_code_and_repair_native_tests_select_the_repair_native_lane_on_pull_requests():
    for path in (
        "src/meshpipeline/cad/repair_v5/loop.py",
        "src/meshpipeline/cad/repair_v4/ops/faces.py",
        "tests/native/test_native_repair_heal.py",
        "tests/native/test_native_cad_repair.py",
        "tests/native/run_tier.sh",
    ):
        scope = classify([path], event_name="pull_request")

        assert scope.full_ci is False, path
        assert scope.run_repair_native is True, path


def test_other_changes_leave_the_repair_native_lane_off():
    for paths in (
        ["src/meshpipeline/runtime/api_server.py"],
        ["tests/native/test_native_engine_execution.py"],
        ["tests/unit/cad/repair_v5/test_crossing.py"],
        ["docs/superpowers/specs/2026-11-29-crs-v5-why-unrepaired.md"],
        ["devtools/validation/v4_eval/crs_subset.py"],
    ):
        assert classify(paths, event_name="pull_request").run_repair_native is False, paths


def test_an_undiffable_or_unknown_change_runs_the_repair_native_lane():
    assert classify([]).run_repair_native is True
    assert classify(["some/unknown/path.bin"]).run_repair_native is True
