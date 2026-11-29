# Responsibility: Prove that the layer featureAngle a GCE mesh run ACTUALLY used leaves the VM
# before the VM deletes itself, as a reading distinguishable from the engine's shipped default.
# Boundaries: `gce_vm.STARTUP_SCRIPT` text, and that text run under bash against a fake mount.
# Nothing here meshes, starts a VM, reaches Google or opens a browser.
#
# THE DEFECT, 2026-11-29. Job af095180 delivered 279,286,964 cells and the reviewer returned
# delivered_with_concerns, one concern being near_interface_resolution: 2.00 of 3 layers retained
# against a floor of 2.25. `engines/cfmesh_conjugate/layers` says in capitals that the coverage
# lever on this part is FEATURE_ANGLE and not any smoother, so the next experiment is a single
# variable at 180 - and BEFORE this change there was no way to prove afterwards that the run had
# used it:
#
#   * the only record of the effective angle was the `featureAngle` line inside the run's own
#     `system/layers/snappyHexMeshDict`, which comes home inside the result archive (~30 GB on
#     this part) and not at all on a run that died before the upload;
#   * the SUBMITTING side cannot answer it either, because
#     `contracts/mesh_execution.submitting_layer_feature_angle` reads the dispatching WORKER's own
#     environment, so one value covers every job that worker submits and all five attempts of
#     each. A set 150 cost a whole run that could not be retried out of;
#   * and a run that was never carried an angle and a run carried an out-of-range one both end up
#     meshing at 120, which from outside the box looks identical.
#
# WHY THE EFFECTIVE VALUE AND NOT THE REQUESTED ONE. `layers._feature_angle` applies the 0..180
# bound and falls back to FEATURE_ANGLE_DEFAULT, deliberately, so "the angle this box was asked
# for" and "the angle the mesher used" are two different numbers whenever the request was
# unusable. The dictionary the mesher wrote is the only artefact that holds the second one, so
# that is what is read - the request is reported beside it, never instead of it.
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from meshpipeline.adapters.mesh_execution.gce_vm import STARTUP_SCRIPT

#: The mount the container's workspace is bound to, and the one path the fragment below is
#: rewritten against so it can run outside a VM.
MOUNT = "/mnt/stateful_partition"
#: The span of the startup script this file runs for real. Markers rather than line numbers: the
#: script is edited often and a numeric slice would silently start measuring the wrong lines.
BEGIN = "# ---- LAYER KNOBS: BEGIN ----"
END = "# ---- LAYER KNOBS: END ----"


def _lines() -> list[str]:
    return [ln.strip() for ln in STARTUP_SCRIPT.splitlines() if ln.strip()
            and not ln.strip().startswith("#")]


def _index_of(pattern: str) -> int:
    for i, ln in enumerate(_lines()):
        if re.search(pattern, ln):
            return i
    raise AssertionError(f"the startup script has no line matching {pattern!r}")


def _fragment() -> str:
    """The recording block, lifted whole out of the shipped script."""
    lines = STARTUP_SCRIPT.splitlines()
    assert BEGIN in lines, (
        f"the startup script carries no {BEGIN!r} marker, so the angle a run used is recorded "
        "nowhere this test can reach - and nowhere a person can either")
    assert END in lines, f"the startup script carries no {END!r} marker"
    start, end = lines.index(BEGIN), lines.index(END)
    assert start < end, (start, end)
    return "\n".join(lines[start + 1:end])


def _run(tmp_path: Path, *, asked: str, dict_text: str | None,
         workspace: str = "ws_plate", rc: int = 0) -> dict[str, str]:
    """Run the shipped fragment against a fake mount and return what it wrote, as key=value.

    The metadata server is a stub `get`, the upload is a stub `curl`, and `$MOUNT` is rewritten to
    a tmpdir. Everything else is the script's own text, unmodified - a test that retyped the shell
    would pass while the shipped script was broken.
    """
    mount = tmp_path / "stateful"
    work = mount / "work"
    if dict_text is not None:
        ldir = work / workspace / "system" / "layers"
        ldir.mkdir(parents=True, exist_ok=True)
        (ldir / "snappyHexMeshDict").write_text(dict_text, encoding="utf-8")
    else:
        work.mkdir(parents=True, exist_ok=True)
    # `set -u` is what the real script runs under, so a fragment that reads an unset name has to
    # fail here rather than on a 64-core box.
    script = (
        "set -u\n"
        'get() { case "$1" in\n'
        f'  instance/attributes/layer-feature-angle) printf %s {asked!r} ;;\n'
        '  instance/attributes/output-uri) printf %s "gs://mesh-bucket/jobs/af095180/output.tar.gz" ;;\n'
        "  *) return 22 ;;\n"
        "esac; }\n"
        'curl() { printf "%s\\n" "$*" >> "$CURLLOG"; }\n'
        f"CURLLOG={str(tmp_path / 'curl.log')!r}\n"
        f"RC={int(rc)}\n"
        'TOKEN=stub-token\n'
        'OUT=$(get instance/attributes/output-uri)\n'
        "BKT=$(echo \"$OUT\" | sed -E 's#^gs://([^/]+)/.*#\\1#')\n"
        "KEY=$(echo \"$OUT\" | sed -E 's#^gs://[^/]+/(.*)/[^/]+$#\\1#' | sed 's#/#%2F#g')\n"
        + _fragment().replace(MOUNT, str(mount))
    )
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, f"the fragment failed: {done.stderr}"
    out = mount / "layer_knobs.txt"
    assert out.is_file(), f"nothing was written to {out}; stderr={done.stderr}"
    got: dict[str, str] = {}
    for line in out.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        got[name] = value
    got["_curl"] = (tmp_path / "curl.log").read_text(encoding="utf-8") if (
        tmp_path / "curl.log").is_file() else ""
    return got


#: A layer dictionary as `layers.render_layers_dict` writes one. Only the two lines this reads are
#: spelled out; the real dictionary is forty lines and none of the rest is this block's business.
def _dict(angle: int, iters: int = 4) -> str:
    return ("addLayersControls\n{\n"
            "    relativeSizes false;\n"
            "    nGrow 0;\n"
            f"    featureAngle              {angle};\n"
            "    maxFaceThicknessRatio     0.5;\n"
            f"    nLayerIter                 {iters};\n"
            "    nRelaxedIter                3;\n}\n")


def test_a_run_that_used_180_says_so(tmp_path):
    """The whole point. An operator who sets the angle for one run must be able to prove, from the
    run's own folder, that the mesher used it - not that the submitting side meant to."""
    got = _run(tmp_path, asked="180", dict_text=_dict(180))
    assert got["layer_feature_angle_used"] == "180", (
        "the angle the mesher wrote into its own dictionary is the only record of what the layer "
        f"pass ran at, and it did not come off the box: {got!r}")
    assert got["layer_feature_angle_asked"] == "180"


def test_the_default_and_a_refused_request_do_not_look_the_same(tmp_path):
    """`layers._feature_angle` ignores an out-of-range value and the shipped 120 stands, on
    purpose. So 181 and "nothing was set" BOTH mesh at 120, and the only thing that separates them
    is what the box was asked for - which is why both numbers are written, not just the effective
    one."""
    refused = _run(tmp_path / "refused", asked="181", dict_text=_dict(120))
    never = _run(tmp_path / "never", asked="", dict_text=_dict(120))
    assert refused["layer_feature_angle_used"] == never["layer_feature_angle_used"] == "120"
    assert refused["layer_feature_angle_asked"] == "181"
    assert "unset" in never["layer_feature_angle_asked"], (
        "a run nothing was carried for has to SAY nothing was carried; printing 120 there is a "
        f"default reported as a measurement: {never!r}")


def test_a_layer_pass_that_never_wrote_a_dictionary_is_not_a_run_at_120(tmp_path):
    """An empty reading is a reading. If the chain died before `conjugate` wrote
    system/layers/snappyHexMeshDict there IS no effective angle, and the words for that are not
    `120` - a reader who saw 120 here would file the experiment as "180 made no difference"."""
    got = _run(tmp_path, asked="180", dict_text=None, rc=1)
    for key in ("layer_feature_angle_used", "layer_iter_used", "layer_dict"):
        assert "unreadable" in got[key], (
            f"{key} reads {got[key]!r} on a run that wrote no dictionary; an unmeasured angle "
            "must never read as a number somebody can cite")
    assert got["layer_feature_angle_asked"] == "180", (
        "what the box was asked for is known even when the mesh is not, and it is the one fact "
        "that tells a dispatch problem from a mesh problem")


def test_the_workspace_may_be_the_mount_itself(tmp_path):
    """The workspace has been a directory under the mount on every run this route has made, but a
    root workspace is the shape that has broken a glob here before (see the root-only workspace
    glob trap), and this block falling back to `<unreadable>` on a perfectly good run would be
    read as the angle not having taken."""
    got = _run(tmp_path, asked="180", dict_text=_dict(180), workspace=".")
    assert got["layer_feature_angle_used"] == "180", got


def test_nlayeriter_is_read_from_the_same_dictionary(tmp_path):
    """HEXERA_LAYER_ITER has a reader - `layers._layer_iter`, through
    `runtime.mesh_invocation.carried_layer_iter` - and, grepped across src/, deploy/ and
    docker-compose.yml, NO producer on either dispatch route: no metadata key, no `-e`, no
    catalogue entry. So LAYER_ITER_DEFAULT 4 is the only value any run has ever used, and the
    dictionary is the only place that can be seen from."""
    got = _run(tmp_path, asked="180", dict_text=_dict(180, iters=6))
    assert got["layer_iter_used"] == "6", got


def test_it_is_written_whether_the_mesh_passed_or_failed(tmp_path):
    """The failure report below it is deliberately conditional - a run that worked pays nothing
    for it. This one must not be: the run whose angle somebody will cite is the run that
    SUCCEEDED, and job af095180 succeeded."""
    ok = _run(tmp_path / "ok", asked="180", dict_text=_dict(180), rc=0)
    bad = _run(tmp_path / "bad", asked="180", dict_text=_dict(180), rc=1)
    assert ok["layer_feature_angle_used"] == bad["layer_feature_angle_used"] == "180"
    assert ok["mesher_exit"] == "0" and bad["mesher_exit"] == "1"
    # and in the script's own text: outside the `if [ "$RC" -ne 0 ]` branch
    guard = _index_of(r'if\s+\[\s+"\$RC"\s+-ne\s+0\s+\]')
    # the `curl` is a continued line, so the object's own name is what is matched, not the host
    upload = _index_of(r"--data-binary @/mnt/stateful_partition/layer_knobs\.txt")
    assert upload < guard, (
        "the angle upload sits inside the failed-run branch, so the runs that matter - the ones "
        "that finished - say nothing about the angle they used")


def test_it_lands_beside_the_result_and_before_the_box_goes(tmp_path):
    """Same bucket and same job folder as output.tar.gz, and sent while the machine still exists.
    Anything after the DELETE runs on a box that is gone."""
    got = _run(tmp_path, asked="180", dict_text=_dict(180))
    assert "mesh-bucket" in got["_curl"], got["_curl"]
    assert "jobs%2Faf095180" in got["_curl"], (
        "the object has to land in the run's own folder, derived from its output-uri, never a "
        f"second place a person has to be told about: {got['_curl']!r}")
    assert "layer_knobs.txt" in got["_curl"]
    upload = _index_of(r"--data-binary @/mnt/stateful_partition/layer_knobs\.txt")
    delete = _index_of(r"-X DELETE")
    assert upload < delete, "what the run knew has to leave the machine before the machine does"


def test_a_refused_upload_does_not_keep_the_box_alive():
    """curl without -f and no `set -e`: this block is a courtesy and must never be the reason a
    64-core box outlives its mesh. The delete's own comment is about this failure mode in the
    other direction, measured at 9.4 idle hours on job b6762d5c."""
    line = [ln for ln in _lines() if "layer_knobs.txt" in ln and "curl" in ln]
    assert line, "the upload line has to be there"
    assert " -f " not in line[0] and not line[0].startswith("curl -sf"), (
        "-f makes curl exit non-zero on an HTTP error, and the next thing in this script is the "
        "self-delete")
    assert not re.search(r"^set -e", STARTUP_SCRIPT, re.MULTILINE)
