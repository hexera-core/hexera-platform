# Responsibility: Fail when an engine's driver starts a mesher without relaying its steps to the run's live line (contracts/mesh_progress.relayed), and prove the relay a driver opens says the mesher's own steps.
from __future__ import annotations

import ast
import asyncio
from pathlib import Path

from meshpipeline.contracts import mesh_progress

ENGINES = Path(__file__).parents[3] / "src" / "meshpipeline" / "engines"
#: what starts a mesher from a driver, handed to a thread
_MESHER_CALLS = {"run_off_the_wall", "run_cartesian_mesh", "run_snappy"}
#: the blocks that relay what it reports
_RELAYS = {"relayed", "relaying", "watched"}


def _name(node) -> str:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _starts_a_mesher(call: ast.Call) -> bool:
    if _name(call.func) != "to_thread" or not call.args:
        return False
    return _name(call.args[0]) in _MESHER_CALLS


def _relays(with_node) -> bool:
    return any(isinstance(i.context_expr, ast.Call) and _name(i.context_expr.func) in _RELAYS for i in with_node.items)


def _unrelayed(path: Path, base: Path = ENGINES) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: list[str] = []

    def walk(node, relayed: bool) -> None:
        if isinstance(node, (ast.With, ast.AsyncWith)) and _relays(node):
            relayed = True
        if isinstance(node, ast.Call) and _starts_a_mesher(node) and not relayed:
            out.append(f"{path.relative_to(base)}:{node.lineno}")
        for child in ast.iter_child_nodes(node):
            walk(child, relayed)

    walk(tree, False)
    return out


def test_every_driver_that_starts_a_mesher_relays_its_steps():
    # dev-areen, 4 Dec: the hex core's driver ran its mesher with no relay open, so every step its beacon held
    # (the wall, the cubes, the layers, the checks) was dropped and the box said "Meshing on the cloud mesher..."
    missing = [where for p in sorted(ENGINES.rglob("*.py")) for where in _unrelayed(p)]
    assert not missing, f"a mesher started with no relay of its steps: {missing}"


def test_the_guard_sees_a_mesher_started_without_a_relay(tmp_path):
    bare = tmp_path / "probe.py"
    bare.write_text("async def drive(ws):\n    return await asyncio.to_thread(run_off_the_wall, ws)\n")
    assert _unrelayed(bare, tmp_path) == ["probe.py:2"]
    bare.write_text("async def drive(ws, p):\n    with mesh_progress.relayed(p, ws, 1):\n"
                    "        return await asyncio.to_thread(run_off_the_wall, ws)\n")
    assert _unrelayed(bare, tmp_path) == []


class _Rec:
    def __init__(self):
        self.said: list[tuple] = []
        self.stages: list[str] = []

    async def anarrate(self, kind, text, *, n=None, of=None, unit="", op_id=""):
        self.said.append((kind, text, op_id))

    async def amesh_stage(self, key, label, op_id=""):
        self.stages.append(key)


def test_a_relayed_run_says_the_hex_cores_steps_in_plain_words(tmp_path):
    rec = _Rec()
    ws = tmp_path / "generation_1" / "attempt_1"
    ws.mkdir(parents=True)

    def mesher():
        # what the mesh client reports from the hex core's beacon (cloud_run_client._relay_progress)
        for key, label in (("wall", "surface"), ("wall_mend", "mending the wall"), ("cubes", "A"),
                           ("checking", "checking the cells"), ("layers", "adding wall layers")):
            mesh_progress.report({"key": key, "label": label})
        return {"rc": 0}

    async def go():
        with mesh_progress.relayed(rec, ws, 1, of=2_000_000, unit="cells"):
            got = await asyncio.to_thread(mesher)
        await asyncio.sleep(0.05)
        return got

    assert asyncio.run(go()) == {"rc": 0}
    assert [t for _, t, _ in rec.said] == ["Meshing the wall", "Mending the wall", "Filling the core with cubes",
                                           "Checking the cells", "Building boundary layers"]
    assert all(op.startswith("mesh_stage:generation_1/attempt_1:1:") for _, _, op in rec.said)


def test_a_step_that_comes_round_again_reads_as_work_moving_on(tmp_path):
    # the hex core's beacon on dev-areen (job 48956607, 4 Dec): it tries its routes in turn, so the fill and the
    # checks come round again - each is a new line, never the route's own code ("A", "P", "A2")
    rec = _Rec()
    beacon = [("wall", "surface"), ("wall_mend", "mending the wall"), ("cubes", "A"), ("checking", "checking"),
              ("layers", "adding wall layers"), ("cubes", "P"), ("checking", "checking"), ("cubes", "A2")]

    async def go():
        with mesh_progress.relayed(rec, tmp_path, 1):
            await asyncio.to_thread(lambda: [mesh_progress.report({"key": k, "label": lb}) for k, lb in beacon])
        await asyncio.sleep(0.05)

    asyncio.run(go())
    assert [t for _, t, _ in rec.said] == [
        "Meshing the wall", "Mending the wall", "Filling the core with cubes", "Checking the cells",
        "Building boundary layers", "Filling the core with cubes again", "Checking the cells again",
        "Filling the core with cubes again"]


def test_again_is_said_only_where_it_reads_plainly():
    from meshpipeline.contracts import narration as N
    assert N.again_words("Meshing the wall") == "Meshing the wall again"
    assert N.again_words("Filling again, with the layers eased where they stopped") == \
        "Filling again, with the layers eased where they stopped"
    assert N.again_words("Improving the elements, round by round") == "Improving the elements, round by round"


def test_no_publisher_relays_nowhere(tmp_path):
    async def go():
        with mesh_progress.relayed(None, tmp_path, 1):
            await asyncio.to_thread(mesh_progress.report, {"key": "wall", "label": "surface"})
    asyncio.run(go())
