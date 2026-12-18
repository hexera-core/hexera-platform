# Responsibility: Verify revision 0030 follows 0029, creates every column version_service reads and writes, and keeps
#   the proposal kinds and states in step with the service.
from __future__ import annotations

import ast
import re
from pathlib import Path

from meshpipeline.application import version_service as VS

SOURCE = (Path(__file__).resolve().parents[3] / "alembic" / "versions" / "0030_mesh_versions.py").read_text()


def _value(name: str) -> str:
    return re.search(rf'^{name}\s*=\s*"([^"]+)"', SOURCE, re.MULTILINE).group(1)


def test_it_follows_the_study_revision():
    assert _value("revision") == "0030_mesh_versions"
    assert _value("down_revision") == "0029_studies"
    assert len(_value("revision")) <= 32


def test_every_column_the_service_uses_is_created():
    for table in (VS.VERSIONS, VS.PROPOSALS):
        for col in table.columns:
            assert f'sa.Column("{col.name}"' in SOURCE, f"{table.name}.{col.name} is not in revision 0030"


def _tuple(name: str) -> tuple:
    return ast.literal_eval(re.search(rf"^{name}\s*=\s*(\(.*?\))\s*$", SOURCE, re.MULTILINE).group(1))


def test_the_proposal_kinds_and_states_match_the_service():
    assert _tuple("KINDS") == VS.PROPOSAL_KINDS
    assert _tuple("STATES") == VS.PROPOSAL_STATES
