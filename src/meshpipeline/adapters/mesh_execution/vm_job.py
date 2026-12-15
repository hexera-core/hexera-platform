# Responsibility: A job of the mesh image run on a VM of its own, outside any run's mesh claim: its workspace sent, its machine started down a ladder of machine types, looked at by its beacon, its result collected and its machine and exchange released - the route the FEA sizing and the CFD simplification check share.
# Boundaries: transport and machines only; what the job is, and what its result means, belong to its caller. Never a mesh of a run (those go through contracts/mesh_execution and their claims).
# Collaborates with: adapters/mesh_execution/gce_vm.py (the machines), gcs_exchange.py and exchange_coordinates.py (the exchange), cloud_run_client.py (the archive and the config check), runtime/mesh_runner.py (runs the job by its engine name), fea_sizing_vm.py and cfd_check_vm.py (the two jobs).
from __future__ import annotations

import hashlib
import json
import logging
import tempfile
import time
from pathlib import Path

import meshpipeline.settings.providers as provcfg

logger = logging.getLogger(__name__)

NEVER_HEARD_S = 900
STALL_S = 600
_STOPPED = frozenset({"TERMINATED", "STOPPED", "STOPPING", "SUSPENDED"})


def _coords(handle: dict):
    from meshpipeline.adapters.mesh_execution.exchange_coordinates import coordinates_for
    return coordinates_for(str(handle.get("op") or ""))


def _bucket():
    from meshpipeline.adapters.mesh_execution.gcs_exchange import storage_client
    return storage_client().bucket(provcfg.GCP_MESH_BUCKET)


def _drop_exchange(op: str, label: str) -> None:
    """Every exchange object of one job, each by name (never a prefix). Best effort."""
    try:
        from meshpipeline.adapters.mesh_execution.exchange_coordinates import coordinates_for
        from meshpipeline.artifact_keys import progress_key_beside
        c = coordinates_for(op)
        bucket = _bucket()
        for k in (c.input_object_key, c.output_object_key, c.result_object_key,
                  progress_key_beside(c.output_object_key)):
            try:
                bucket.blob(k).delete()
            except Exception:  # noqa: BLE001 - not there is the state wanted
                pass
    except Exception as exc:  # noqa: BLE001 - the bucket's lifecycle tidies what is left
        logger.info("%s: its exchange was not tidied (%s)", label, type(exc).__name__)


class VmJob:
    """One kind of mesh-image job on a VM of its own. A subclass names it: its engine (what the mesh image runs),
    the prefix its exchange identity is derived under, the words its logs use, the rule it answers to, and the
    exception it raises when no machine could be had."""
    engine: str = ""
    key_prefix: str = ""
    label: str = ""
    rule: str = ""
    not_started: type[Exception] = RuntimeError
    #: what is sent, and what a running one is doing, in its words
    subject: str = "workspace"
    running: str = "running"

    def operation_key(self, key: str) -> str:
        """The exchange identity of one job (64 hex: exchange_coordinates), from the caller's own key: the same job
        derives the same coordinates and the same VM name."""
        return hashlib.sha256(f"{self.key_prefix}|{key}".encode()).hexdigest()

    def machines(self) -> list[dict]:
        """The machines asked for, in order: the speed machine, then its fallback (RUN-10's two fast rungs)."""
        from meshpipeline.contracts import mesh_machine as MM
        return [{"where": "gce", "machine": m.name, "cpus": m.cpus, "memory_gib": m.memory_gib,
                 "workspace_gib": 0.0, "why": self.engine} for m in (MM.speed_machine(), MM.speed_fallback())]

    def start(self, ws: Path, *, key: str, timeout_s: int) -> dict:
        from meshpipeline.adapters.mesh_execution import gce_vm as G
        from meshpipeline.adapters.mesh_execution.cloud_run_client import (
            _UPLOAD_CHUNK_BYTES,
            _UPLOAD_TIMEOUT_S,
            _tar_dir,
            require_cloudrun_config,
        )
        from meshpipeline.adapters.mesh_execution.exchange_coordinates import coordinates_for
        from meshpipeline.contracts.mesh_execution import SubmissionIndeterminate

        try:
            require_cloudrun_config()
        except Exception as exc:  # noqa: BLE001 - no big-machine route here
            raise self.not_started(f"no big-machine route ({type(exc).__name__})") from None
        op = self.operation_key(key)
        c = coordinates_for(op)
        bucket_name = str(provcfg.GCP_MESH_BUCKET)
        try:
            _bucket().blob(c.input_object_key, chunk_size=_UPLOAD_CHUNK_BYTES).upload_from_string(
                _tar_dir(Path(ws)), content_type="application/gzip", timeout=_UPLOAD_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - nothing started
            _drop_exchange(op, self.label)
            raise self.not_started(f"the {self.subject} could not be sent ({type(exc).__name__})") from None
        tried: list[str] = []
        for decision in self.machines():
            name = str(decision["machine"])
            try:
                ref = G.trigger_vm(input_uri=f"gs://{bucket_name}/{c.input_object_key}",
                                   output_uri=f"gs://{bucket_name}/{c.output_object_key}", engine=self.engine,
                                   timeout=int(timeout_s), operation_key=op, decision=decision, holder="")
            except SubmissionIndeterminate as exc:
                # THE ANSWER NEVER CAME: the VM may exist - deleted by the name both sides derive, then the next rung
                gone = G.find_vm(G.instance_name(op, name))
                if gone is not None:
                    G.delete_vm(gone, why=f"its start was never confirmed (the {self.label} moves on)")
                tried.append(f"{name}: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001 - no quota, none free, no permission: the next rung
                tried.append(f"{name}: {type(exc).__name__}: {str(exc)[:200]}")
                logger.warning("%s: no %s VM (%s: %s)", self.label, name, type(exc).__name__, str(exc)[:200])
                continue
            cores = int(decision["cpus"]) // 2
            logger.warning("%s runs on a %s VM (%s, %s)", self.label, name, ref.instance_name.rsplit("/", 1)[-1],
                           self.rule)
            return {"op": op, "vm": ref.instance_name, "machine": name, "cores": cores, "started_at": time.time()}
        _drop_exchange(op, self.label)
        raise self.not_started("; ".join(tried) or "no machine named")

    def look(self, handle: dict) -> dict:
        try:
            from meshpipeline.artifact_keys import progress_key_beside
            c = _coords(handle)
            bucket = _bucket()
            if bucket.blob(c.result_object_key).exists():
                return {"state": "done", "why": "its result is written"}
            beacon = bucket.get_blob(progress_key_beside(c.output_object_key))
            updated = getattr(beacon, "updated", None) if beacon is not None else None
            heard = None if updated is None else max(0.0, time.time() - updated.timestamp())
        except Exception as exc:  # noqa: BLE001 - not known is still running: looked at again next time
            logger.info("%s: its VM could not be looked at (%s)", self.label, type(exc).__name__)
            return {"state": "running", "why": "not known"}
        age = time.time() - float(handle.get("started_at") or time.time())
        if heard is None and age > NEVER_HEARD_S:
            return {"state": "lost", "why": f"its VM never reported in {NEVER_HEARD_S // 60} minutes"}
        if heard is not None and heard > STALL_S:
            return {"state": "lost", "why": f"its VM stopped answering ({int(heard) // 60} minutes without a word)"}
        if heard is None or heard > 120:
            # quiet for a while: the machine itself says whether it is still there
            from meshpipeline.adapters.mesh_execution import gce_vm as G
            vm = G.describe_vm(str(handle.get("vm") or "").rsplit("/", 1)[-1])
            if vm is not None and str(vm.get("status") or "") in _STOPPED:
                return {"state": "lost", "why": f"its VM has stopped ({vm.get('status')})"}
        return {"state": "running", "why": self.running}

    def collect(self, handle: dict, dest: Path) -> dict:
        from meshpipeline.sandbox.safe_extract import safe_extract_tar
        c = _coords(handle)
        bucket = _bucket()
        result = json.loads(bucket.blob(c.result_object_key).download_as_bytes())
        if not isinstance(result, dict):
            raise ValueError(f"the {self.label}'s result is not a result")
        with tempfile.TemporaryDirectory(prefix=f"{self.key_prefix}_back_") as tmp:
            archive = Path(tmp) / "result.tar.gz"
            bucket.blob(c.output_object_key).download_to_filename(str(archive))
            safe_extract_tar(path=archive, dest=str(dest))
        return result

    def release(self, handle: dict, *, why: str) -> None:
        try:
            from meshpipeline.adapters.mesh_execution import gce_vm as G
            name = str(handle.get("vm") or "")
            if name:
                G.delete_vm(G.VmReference(name), why=f"{self.label}: {why}")
        except Exception as exc:  # noqa: BLE001 - its own end and the sweep are the backstops
            logger.warning("%s: its VM was not deleted (%s)", self.label, type(exc).__name__)
        _drop_exchange(str(handle.get("op") or ""), self.label)


__all__ = ["NEVER_HEARD_S", "STALL_S", "VmJob"]
