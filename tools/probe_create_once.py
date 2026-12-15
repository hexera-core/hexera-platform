# Responsibility: Live proof that the object store's create-if-absent is atomic on the real bucket: in each round two
# writers race for one new key under a throwaway prefix (probe/createonce/<uuid>), exactly one may win, and a third
# write after them must lose. The key is deleted after every round. The engineer's mid-run message slots and claims
# depend on this (engineer/record._create); nothing in the product changes when this runs.
# Boundaries: a manual operator check, never run by the test suite. It uses the product's own store adapter with the
# process's settings (adapters/object_storage/factory.build_object_store: the MINIO_* environment the worker has), and
# prints no credentials - only the endpoint host, the bucket, the key and the outcome.
# Usage: with the worker's environment loaded, from the repo root:
#   PYTHONPATH=src python tools/probe_create_once.py [--rounds 5]
# Exit 0 (PASS) only when every round had exactly one winner and the late write lost; 1 (FAIL) otherwise; 2 when the
# store could not be reached.
from __future__ import annotations

import argparse
import sys
import tempfile
import threading
import uuid
from pathlib import Path

from meshpipeline.adapters.object_storage.factory import build_object_store

PREFIX = "probe/createonce"


def one_round(store, key: str, tmp: Path) -> tuple[list[bool | None], bool | None, bytes | None, list[str]]:
    bodies = []
    for i in range(3):
        p = tmp / f"writer{i}.json"
        p.write_text(f'{{"writer": {i}, "key": "{key}"}}', encoding="utf-8")
        bodies.append(p)
    gate = threading.Barrier(2)
    won: list[bool | None] = [None, None]
    errors: list[str] = []

    def write(i: int) -> None:
        try:
            gate.wait(timeout=30)
            won[i] = bool(store.create_object_if_absent(local_path=bodies[i], object_key=key,
                                                        content_type="application/json"))
        except Exception as exc:  # noqa: BLE001 - reported as the round's error
            errors.append(f"writer {i}: {type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=write, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    late = None
    try:
        late = bool(store.create_object_if_absent(local_path=bodies[2], object_key=key,
                                                  content_type="application/json"))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"late writer: {type(exc).__name__}: {exc}")
    try:
        stored = store.get_bytes(object_key=key)
    except Exception as exc:  # noqa: BLE001
        stored = None
        errors.append(f"read back: {type(exc).__name__}: {exc}")
    return won, late, stored, errors


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rounds", type=int, default=5)
    args = ap.parse_args()
    import meshpipeline.settings.providers as provcfg
    store = build_object_store()
    if not callable(getattr(store, "create_object_if_absent", None)):
        print(f"FAIL: {type(store).__name__} has no create_object_if_absent")
        return 1
    print(f"store {type(store).__name__}  endpoint {provcfg.MINIO_ENDPOINT}  bucket "
          f"{getattr(store, '_bucket', '?')}  rounds {args.rounds}")
    ok = True
    for r in range(1, args.rounds + 1):
        key = f"{PREFIX}/{uuid.uuid4().hex}"
        with tempfile.TemporaryDirectory() as tmp:
            try:
                won, late, stored, errors = one_round(store, key, Path(tmp))
            finally:
                try:
                    store.delete_object(object_key=key)
                except Exception as exc:  # noqa: BLE001
                    print(f"  (could not delete {key}: {type(exc).__name__}: {exc})")
        winners = sum(1 for w in won if w)
        kept = stored.decode("utf-8", "replace") if stored is not None else "nothing"
        good = winners == 1 and late is False and not errors
        ok = ok and good
        print(f"round {r}: {winners} of 2 racing writers won; late writer won={late}; stored {kept}; "
              f"{'OK' if good else 'BAD'}")
        for e in errors:
            print(f"  error: {e}")
        if errors and all(w is None for w in won):
            print("FAIL: the store could not be reached")
            return 2
    print("PASS: exactly one writer wins on this bucket" if ok else
          "FAIL: create-if-absent is NOT atomic on this bucket - mid-run messages can be lost or built twice")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
