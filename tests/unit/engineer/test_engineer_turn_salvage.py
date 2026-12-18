"""NODE-2: a turn that raised after a valid build delivers that build; a turn that built nothing stops with its out."""
from __future__ import annotations

from types import SimpleNamespace


def salvage_turn(session):
    # (imported at call time: importing the engineer at collection changes the tool registry other folders' tests read)
    from meshpipeline.engines.fea_engineer import salvage_turn as got
    return got(session)


class _Session:
    def __init__(self, builds, best):
        self.s = {"builds": builds, "delivered": None, "controls": []}
        self.t = {"best": best}
        self.saved = 0

    def _mark_delivered(self, out):
        from meshpipeline.engineer.session import TurnOutcome
        assert isinstance(out, TurnOutcome)
        best = self.t["best"]
        self.s["delivered"] = best
        out.delivered = best
        out.mesh_path = self.s["builds"][best]["mesh_path"]

    def save(self):
        self.saved += 1


def test_a_valid_build_is_delivered_when_the_turn_raised(tmp_path):
    mesh = tmp_path / "b3.msh"
    mesh.write_text("$MeshFormat")
    sess = _Session({"b3": {"ok": True, "mesh_path": str(mesh)}}, "b3")
    out = salvage_turn(sess)
    assert out is not None and out.delivered == "b3" and out.mesh_path == str(mesh)
    assert sess.s["delivered"] == "b3" and sess.saved == 1
    assert "build b3" in out.messages[0] and "fault on our side" in out.messages[0]


def test_nothing_built_means_no_salvage(tmp_path):
    assert salvage_turn(_Session({}, None)) is None


def test_a_failed_or_missing_build_is_never_delivered(tmp_path):
    assert salvage_turn(_Session({"b1": {"ok": False, "mesh_path": str(tmp_path / "x.msh")}}, "b1")) is None
    assert salvage_turn(_Session({"b1": {"ok": True, "mesh_path": str(tmp_path / "gone.msh")}}, "b1")) is None


def test_a_session_without_a_turn_is_not_salvaged():
    assert salvage_turn(SimpleNamespace(s={"builds": {}}, t=None)) is None
