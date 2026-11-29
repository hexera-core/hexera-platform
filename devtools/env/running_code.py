# Responsibility: Answer "what code is actually running right now?" for the local stack and the Cloud Run mesh job.
# Boundaries: it reads Docker, git and Cloud Run and changes none of them; it never builds, pulls, starts or deploys.

# WHY THIS EXISTS. On 2026-11-28, three separate fixes were each believed live when they were not,
# at roughly 20 minutes apiece:
#   1. a parallel transfer had silently fallen back to a single stream - only a log line said so,
#   2. the worker was rebuilt to ship a change the API container actually serves,
#   3. the viewer panel payload turned out to be BAKED INTO THE viewer_data ARTIFACT AT DELIVERY,
#      so even a correct rebuild cannot change a delivery that already happened.
# Every one of those is a question about which bytes are executing, and none of them was answerable
# in one place. This is that place.
#
# IT REFUSES TO GUESS. An unstamped image, an unreadable digest and an unreachable registry are
# reported as "cannot prove", never as a pass - because the failure being prevented is believing a
# false "current". See the `Verdict` docstring.
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]

# THE one working-tree digest authority. The Makefile stamps $(SOURCE_DIGEST) from this script into
# every application image as MESH_SOURCE_TREE, tests/integration/preflight.py compares against it,
# and tests/native/assert_mesh_image_current.sh recomputes it. A digest computed any other way here
# would make a correctly built image look stale, so this calls the script instead of hashing.
DIGEST_SCRIPT = ROOT / "tests" / "integration" / "source_digest.sh"

# The image stamp, in the SAME lookup order the Makefile's `dev-images` target uses: an OCI revision
# label first (for an image built elsewhere that records its source that way), then the environment
# variable the Dockerfile promotes from its build arg.
#
# MEASURED, 2026-11-29: the Dockerfile's four LABEL blocks set image.title, .version, .description
# and .licenses and NEVER image.revision, and the mesh image behind dev-rehaan-mesh carries the same
# four. So in this repository the label lookup always comes back empty and the env var is the
# ordinary path, not a fallback. The label is still tried first so a foreign image is not misread.
REVISION_LABEL = "org.opencontainers.image.revision"
STAMP_ENV = "MESH_SOURCE_TREE"

# A 64-hex sha256. Used only to tell a real digest apart from the two non-answers below.
_DIGEST = re.compile(r"\A[0-9a-f]{64}\Z")

# THE TWO WAYS AN IMAGE SAYS NOTHING, which are different and must be reported differently:
#   ""        - a bare `docker compose build`. docker-compose.yml passes MESH_SOURCE_TREE:
#               ${MESH_SOURCE_TREE-}, and an unset variable renders as the EMPTY STRING, which
#               overrides the Dockerfile's ARG default rather than leaving it in force.
#   "unknown" - the Dockerfile's `ARG MESH_SOURCE_TREE=unknown` default, i.e. a plain `docker build`
#               with no --build-arg. MEASURED 2026-11-27: every image the release gate published
#               read back "unknown" from the registry, which is the defect that test
#               tests/unit/dev/test_mesh_image_freshness.py::test_the_release_build_stamps_it_too
#               was written for.
UNSTAMPED = ""
UNKNOWN = "unknown"

# Only reads. The subcommand allowlist is enforced rather than left as a convention because the
# incident that justifies it is a refusal path that MUTATED: a stale-image warning in this repo once
# ran `make rebuild` while composing its own message, replacing the four running services in the act
# of complaining about them. `docker compose` is absent on purpose - naming a container through
# Compose means loading the project, and loading the project is what lets it decide something is out
# of date and reconcile it. `docker run`/`exec` are absent for the same reason the integration
# preflight avoids them: starting a process inside a container is not a way to read it.
READ_ONLY_DOCKER = (("ps",), ("inspect",), ("image", "inspect"))

# A bearer token may only be sent to Google's own container registries. The image reference below
# arrives from Cloud Run, i.e. from outside this process, and a reference naming some other host
# would otherwise make this script post the developer's access token to it.
_REGISTRY_HOST = re.compile(r"\A([a-z0-9-]+-)?docker\.pkg\.dev\Z|\A(([a-z0-9-]+\.)?gcr\.io)\Z")

C = {"ok": "\033[32m", "bad": "\033[31m", "warn": "\033[33m", "dim": "\033[2m",
     "bold": "\033[1m", "off": "\033[0m"}
if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
    C = dict.fromkeys(C, "")


class Verdict:
    """The four answers, and the rule that an absence is never a pass.

    MATCHES is the only one that permits "this is running your checkout". DIFFERS, UNPROVABLE and
    UNREACHABLE are all failures of proof and all exit non-zero: a 0, an empty string and a timeout
    are READINGS, and rendering any of them as a pass is the exact bug this script exists to stop.
    """

    MATCHES = "MATCHES"
    DIFFERS = "BEHIND/AHEAD"
    UNPROVABLE = "CANNOT PROVE"
    UNREACHABLE = "NOT VERIFIED"


_FAILED: list[str] = []


def _mark(verdict: str, what: str) -> str:
    colour = {Verdict.MATCHES: "ok", Verdict.DIFFERS: "bad"}.get(verdict, "warn")
    if verdict != Verdict.MATCHES:
        _FAILED.append(what)
    return f"{C[colour]}{verdict}{C['off']}"


def _docker(*args: str) -> str | None:
    """A read, or None. Never raises: a stopped daemon is a finding, not a crash."""
    if not any(args[: len(allowed)] == allowed for allowed in READ_ONLY_DOCKER):
        raise AssertionError(
            f"running_code tried `docker {' '.join(args)}`, which is not one of {READ_ONLY_DOCKER}. "
            "This script may only read.")
    try:
        done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _git(*args: str) -> str | None:
    try:
        done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.rstrip("\n") if done.returncode == 0 else None


def _stamp_of(kind: str, ref: str) -> str | None:
    """The stamp recorded for a container or an image, or None if the object cannot be read.

    Read from the RECORDED CONFIGURATION, so a container reports the bytes it was started with -
    which is the whole point. A container keeps the image it was created from; rebuilding the tag
    does not change the running process, and conflating the two is incident 2 above.
    """
    inspect = ("inspect",) if kind == "container" else ("image", "inspect")
    label = _docker(*inspect, "-f", f'{{{{index .Config.Labels "{REVISION_LABEL}"}}}}', ref)
    if label:
        return label
    env = _docker(*inspect, "-f", "{{range .Config.Env}}{{println .}}{{end}}", ref)
    if env is None:
        return None
    for line in env.splitlines():
        name, sep, value = line.partition("=")
        if sep and name == STAMP_ENV:
            return value
    # The key is absent entirely: an upstream image that was never built from this tree. Distinct
    # from a present-but-empty stamp, which is one of ours built the unsupported way.
    return None


def _describe(stamp: str | None, want: str) -> tuple[str, str]:
    """(verdict, why) for one stamp against the working tree."""
    if stamp is None:
        return Verdict.UNPROVABLE, "no stamp recorded at all (not built from this tree, or unreadable)"
    if stamp == UNSTAMPED:
        return Verdict.UNPROVABLE, "UNSTAMPED - built by a bare `docker compose build`, so it cannot prove anything"
    if stamp == UNKNOWN:
        return Verdict.UNPROVABLE, "stamp is the Dockerfile default `unknown` - a `docker build` with no --build-arg"
    if not want:
        return Verdict.UNPROVABLE, "the working-tree digest could not be computed, so nothing can be compared"
    if not _DIGEST.match(stamp):
        # Neither a digest nor one of the two known non-answers. Comparing it would report DIFFERS,
        # which claims the image was built from some other tree - but a malformed stamp means the
        # build argument was mangled, and what it was built from is simply not recorded.
        return Verdict.UNPROVABLE, f"the stamp {stamp[:24]!r} is not a sha256 - it records no tree"
    if stamp == want:
        return Verdict.MATCHES, ""
    return Verdict.DIFFERS, f"built from tree {stamp[:12]}, this tree is {want[:12]}"


def _env_values(*names: str) -> dict[str, str]:
    """Named values from .env, and ONLY those names.

    The whole file is never printed or returned: it holds the database password, the MinIO keys and
    the LLM provider keys. Parsed here rather than sourced because sourcing it would execute it.
    """
    found: dict[str, str] = {}
    path = ROOT / ".env"
    if not path.exists():
        return found
    for raw in path.read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.removeprefix("export ").strip()
        if key in names:
            found[key] = value.strip().strip('"').strip("'")
    return found


def working_tree() -> tuple[str, str, list[str]]:
    head = _git("rev-parse", "HEAD") or ""
    dirty = [ln for ln in (_git("status", "--porcelain") or "").splitlines() if ln.strip()]
    try:
        done = subprocess.run(["bash", str(DIGEST_SCRIPT)], cwd=ROOT,
                              capture_output=True, text=True, timeout=300)
        # The digest script REFUSES on its own terms - untracked files inside a directory the
        # Dockerfile copies - and that refusal is ours too. An empty digest then makes every
        # comparison below UNPROVABLE instead of accidentally agreeing with an unstamped image.
        digest = done.stdout.strip() if done.returncode == 0 else ""
        if not digest:
            print(f"  {C['warn']}the working-tree digest could not be computed:{C['off']} "
                  f"{(done.stderr or '').strip().splitlines()[-1] if done.stderr.strip() else 'no output'}")
    except (OSError, subprocess.SubprocessError):
        digest = ""
    return head, digest, dirty


def built_services() -> list[str]:
    """The services Compose BUILDS, read from docker-compose.yml itself.

    Not a list kept here. The Makefile names the same five in three places; a sixth copy would be a
    sixth thing to forget, and a service added to Compose but not here would be silently unchecked.
    """
    try:
        import yaml
    except ImportError:
        return []
    try:
        doc = yaml.safe_load((ROOT / "docker-compose.yml").read_text()) or {}
    except (OSError, ValueError):
        return []
    services = doc.get("services") or {}
    return [name for name, body in services.items() if isinstance(body, dict) and body.get("build")]


def _compose_project_name() -> str:
    """How Compose would name this project, from the ONE place that already gets it right.

    tests/integration/preflight.py::project_name implements the v2 rule and records why: "Stripping
    dashes was the v1 rule, and under v2 it made every checkout in a hyphenated directory - this one
    included - look at a project that does not exist." A second copy here would be a second chance
    to reintroduce that. Only reached when nothing is running, so discovery by label cannot answer.
    """
    try:
        spec = importlib.util.spec_from_file_location(
            "_running_code_preflight", ROOT / "tests" / "integration" / "preflight.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.project_name()
    except Exception:  # noqa: BLE001 - a naming guess is never worth failing the whole report
        return ""


def local_stack(digest: str) -> None:
    print(f"\n{C['bold']}LOCAL STACK{C['off']}  {C['dim']}(docker compose){C['off']}")

    # Discovered by the WORKING-DIRECTORY label, not by a project name computed from this path.
    # Compose records the directory it loaded the project from, so this finds the stack that belongs
    # to THIS checkout even if the project was renamed - and it cannot be fooled by a second
    # checkout running its own stack under a different project name on the same machine.
    rows = _docker("ps", "-a", "--filter", f"label=com.docker.compose.project.working_dir={ROOT}",
                   "--format", '{{.Label "com.docker.compose.service"}}\t{{.ID}}\t{{.State}}'
                               '\t{{.Label "com.docker.compose.project"}}')
    if rows is None:
        print(f"  {_mark(Verdict.UNREACHABLE, 'local stack')}  the Docker daemon could not be read "
              "- nothing here is verified")
        return

    running: dict[str, tuple[str, str]] = {}
    projects: set[str] = set()
    for line in rows.splitlines():
        parts = line.split("\t")
        if len(parts) != 4 or not parts[0]:
            continue
        service, cid, state, project = parts
        projects.add(project)
        if state == "running":
            running[service] = (cid, project)

    services = built_services()
    if not services:
        print(f"  {_mark(Verdict.UNREACHABLE, 'compose service list')}  docker-compose.yml could not "
              "be parsed, so the list of built services is unknown")
        return
    if len(projects) > 1:
        # Two projects loaded from one directory means two stacks with the same service names, and
        # the report would otherwise pick one of them alphabetically and describe it as "the" stack.
        print(f"  {C['warn']}more than one Compose project claims this directory: "
              f"{', '.join(sorted(projects))} - the images below are read from "
              f"{sorted(projects)[0]}{C['off']}")
    project = sorted(projects)[0] if projects else _compose_project_name()
    if not projects:
        print(f"  {C['warn']}no container, running or stopped, belongs to this directory{C['off']} "
              f"{C['dim']}- the stack has not been started here (`make dev-up`){C['off']}")

    for service in sorted(services):
        tag = f"{project}-{service}" if project else service
        if service not in running:
            stamp = _stamp_of("image", tag)
            verdict, why = _describe(stamp, digest)
            # NOT RUNNING is reported against the IMAGE, and it is never a pass: no container means
            # this service is not serving anything, whatever its image was built from.
            _FAILED.append(f"{service} (not running)")
            print(f"  {service:<16} {C['warn']}NOT RUNNING{C['off']}  "
                  f"{C['dim']}image {tag}: {verdict}{(' - ' + why) if why else ''}{C['off']}")
            continue

        cid, _project = running[service]
        verdict, why = _describe(_stamp_of("container", cid), digest)
        line = f"  {service:<16} {_mark(verdict, service)}"
        if why:
            line += f"  {C['dim']}{why}{C['off']}"
        print(line)

        # REBUILT BUT NOT RESTARTED. The container holds the image it was created from; a rebuild
        # of the tag leaves the old process running. This is incident 2's shape exactly - a build
        # that succeeded while the thing answering requests never changed.
        container_image = _docker("inspect", "-f", "{{.Image}}", cid)
        tag_image = _docker("image", "inspect", "-f", "{{.Id}}", tag)
        if container_image and tag_image and container_image != tag_image:
            _FAILED.append(f"{service} (rebuilt, not restarted)")
            print(f"  {' ':<16} {C['bad']}REBUILT BUT NOT RESTARTED{C['off']}  {C['dim']}the "
                  f"{tag} image has been rebuilt since this container started; the running process "
                  f"is still the old image{C['off']}")


def _registry_stamp(image: str) -> tuple[str | None, str]:
    """(stamp, note) read from a registry image's config blob, without pulling it.

    The config blob is where the Dockerfile's ENV lands, and it is the only place a released image
    records its source tree - `gcloud artifacts docker images describe` reports the digest and size
    but not the environment, which is why this speaks the registry API directly.
    """
    ref = image.strip()
    host, _, rest = ref.partition("/")
    if not _REGISTRY_HOST.match(host):
        return None, f"refusing to send a credential to {host or '<no host>'} - not a Google registry"
    repo, sep, version = rest.rpartition("@")
    if not sep:
        repo, sep, version = rest.rpartition(":")
    if not sep or not repo:
        return None, f"could not split a repository and version out of {ref}"
    try:
        token = subprocess.run(["gcloud", "auth", "print-access-token"],
                               capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None, "gcloud could not be run to get an access token"
    if token.returncode != 0 or not token.stdout.strip():
        return None, "no gcloud access token - run: gcloud auth login"

    def fetch(path: str, accept: str) -> dict | None:
        req = urllib.request.Request(  # noqa: S310 - host validated against _REGISTRY_HOST above
            f"https://{host}/v2/{repo}/{path}",
            headers={"Authorization": f"Bearer {token.stdout.strip()}", "Accept": accept})
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.loads(resp.read())
        except (urllib.error.URLError, OSError, ValueError):
            return None

    manifest = fetch(f"manifests/{version}",
                     "application/vnd.oci.image.manifest.v1+json, "
                     "application/vnd.docker.distribution.manifest.v2+json")
    if not manifest:
        return None, "the manifest could not be read from the registry"
    config_digest = (manifest.get("config") or {}).get("digest")
    if not config_digest:
        return None, "the manifest names no config blob (a multi-architecture index?)"
    config = fetch(f"blobs/{config_digest}", "application/json")
    if not config:
        return None, "the config blob could not be read from the registry"
    body = config.get("config") or {}
    labelled = (body.get("Labels") or {}).get(REVISION_LABEL)
    if labelled:
        return labelled, "from the OCI revision label"
    for entry in body.get("Env") or []:
        name, sep, value = entry.partition("=")
        if sep and name == STAMP_ENV:
            return value, f"built {config.get('created', 'at an unrecorded time')}"
    return None, "the image records no source stamp at all"


def mesh_job(digest: str) -> None:
    print(f"\n{C['bold']}CLOUD RUN MESH JOB{C['off']}  {C['dim']}(where every mesh actually runs){C['off']}")

    # CLOUDRUN_JOB FIRST, because that is the name the APPLICATION reads: settings/providers.py
    # exposes CLOUDRUN_JOB, inventory.py declares it required, and cloud_run_client.py and
    # gce_vm.py build the job path from it. CLOUDRUN_MESH_JOB is the DEPLOY side's name for the
    # same job (deploy/gcp/scripts/*) and is accepted second as an alias.
    #
    # THIS ORDER IS THE WHOLE CHECK. In this checkout CLOUDRUN_MESH_JOB is unset and CLOUDRUN_JOB
    # is dev-rehaan-mesh, so a script that read only the deploy-side name would report "no mesh job
    # configured" about a job that is configured and running. That is the same reader/writer
    # name-mismatch this codebase has already shipped once.
    env = _env_values("CLOUDRUN_JOB", "CLOUDRUN_MESH_JOB", "GCP_REGION", "GCP_PROJECT_ID")
    job = env.get("CLOUDRUN_JOB") or env.get("CLOUDRUN_MESH_JOB") or ""
    source = "CLOUDRUN_JOB" if env.get("CLOUDRUN_JOB") else "CLOUDRUN_MESH_JOB"
    region, project = env.get("GCP_REGION", ""), env.get("GCP_PROJECT_ID", "")
    if not (job and region and project):
        print(f"  {_mark(Verdict.UNREACHABLE, 'mesh job')}  .env names no job/region/project "
              "(CLOUDRUN_JOB, GCP_REGION, GCP_PROJECT_ID) - the cloud side is unverified")
        return
    print(f"  {C['dim']}job {job} ({source})  region {region}  project {project}{C['off']}")

    try:
        done = subprocess.run(
            ["gcloud", "run", "jobs", "describe", job, "--region", region, "--project", project,
             "--format=value(spec.template.spec.template.spec.containers[0].image)"],
            capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.SubprocessError):
        print(f"  {_mark(Verdict.UNREACHABLE, 'mesh job')}  gcloud could not be run")
        return
    image = done.stdout.strip()
    if done.returncode != 0 or not image:
        print(f"  {_mark(Verdict.UNREACHABLE, 'mesh job')}  the job could not be described "
              "- no mesh was started, and nothing about the cloud image is known")
        return
    print(f"  image  {image}")

    stamp, note = _registry_stamp(image)
    verdict, why = _describe(stamp, digest)
    print(f"  {'stamp':<6} {_mark(verdict, 'mesh job image')}  "
          f"{C['dim']}{why or note}{C['off']}")
    if stamp is None and note:
        print(f"  {' ':<6} {C['dim']}{note}{C['off']}")

    # THE ANCESTRY QUESTION, ANSWERED HONESTLY RATHER THAN GUESSED. MESH_SOURCE_TREE is a sha256 of
    # the tracked working tree's CONTENT (tests/integration/source_digest.sh), not a commit: it has
    # no parents, so "is it an ancestor of HEAD" is not a question it can answer. The only thing
    # that could answer it is a recorded commit, and the Dockerfile never writes
    # org.opencontainers.image.revision - measured on this very image, which carries only
    # image.title/.version/.description/.licenses. So a DIFFERS above means "not these bytes"; it
    # does NOT tell you whether the cloud image is older or newer than your checkout.
    print(f"  {C['dim']}ancestry vs HEAD: NOT DERIVABLE - the stamp is a content digest with no "
          f"parents, and the image records no commit ({REVISION_LABEL} is never set).{C['off']}")


def main() -> int:
    head, digest, dirty = working_tree()
    print(f"{C['bold']}WHAT IS ACTUALLY RUNNING{C['off']}  {C['dim']}{ROOT}{C['off']}")
    print(f"\n{C['bold']}WORKING TREE{C['off']}")
    print(f"  HEAD    {head or '<unknown>'}")
    print(f"  digest  {digest or '<could not be computed>'}  {C['dim']}(tests/integration/source_digest.sh){C['off']}")
    if dirty:
        # A dirty tree is reported before every comparison below because it EXPLAINS them: the
        # digest is computed from the files on disk, so with anything modified an image can only
        # match by accident. This is not a pass or a fail, it is the context for both.
        print(f"  {C['warn']}DIRTY{C['off']}   {len(dirty)} uncommitted path(s) - the digest above "
              "describes your edits, not any commit:")
        for line in dirty[:8]:
            print(f"            {C['dim']}{line}{C['off']}")
        if len(dirty) > 8:
            print(f"            {C['dim']}... and {len(dirty) - 8} more{C['off']}")
    else:
        print(f"  {C['ok']}clean{C['off']}   the digest above is this commit's tree")

    local_stack(digest)
    if "--no-cloud" not in sys.argv:
        mesh_job(digest)
    else:
        print(f"\n{C['bold']}CLOUD RUN MESH JOB{C['off']}  {C['dim']}skipped (--no-cloud){C['off']}")
        _FAILED.append("mesh job (skipped)")

    # THE WARNING THAT COST 20 MINUTES. api/v1/simulation.py::_viewer_data looks the viewer payload
    # up as a STORED ARTIFACT (VIEWER_LOGICAL_KEY) and json.loads the bytes out of the object store.
    # It computes nothing, so the panel a delivered job shows is the panel that was written when it
    # was delivered. Everything above can read MATCHES and an old job will still show its old panel.
    print(f"\n{C['bold']}BEFORE YOU BELIEVE A FIX REACHED THE VIEWER{C['off']}")
    print("  The viewer panel payload is BAKED INTO THE viewer_data ARTIFACT AT DELIVERY.")
    print("  api/v1/simulation.py::_viewer_data reads a stored artifact out of the object store; it")
    print("  computes nothing on request. So rebuilding or restarting a container does NOT change an")
    print("  already-delivered job. A panel fix only shows up on a job delivered AFTER the fix.")

    print(f"\n{C['bold']}VERDICT{C['off']}")
    if _FAILED:
        print(f"  {C['bad']}NOT PROVABLY YOUR CHECKOUT{C['off']} - {len(_FAILED)} surface(s): "
              f"{', '.join(_FAILED)}")
        print(f"  {C['dim']}A 'cannot prove' is not a pass. Rebuild the supported way "
              f"(`make rebuild`), which stamps the image with this tree.{C['off']}")
        return 1
    print(f"  {C['ok']}every checked surface is provably built from this working tree{C['off']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
