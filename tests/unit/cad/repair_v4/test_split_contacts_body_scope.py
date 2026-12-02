# Responsibility: Verify the split family's body scope (`split.body_scope`): a split hands the splitter only the
#                 bodies that own its target faces plus the bodies joined to them through shared topology, never
#                 a body that merely touches them (CRS v5 r2 contacts, 80c009cb7456: 23 solids -> 81 on every split).
# Boundaries: pure - no kernel. The OCP side (`split_in_bodies`) is measured in the lab (mesh image only).
from __future__ import annotations

from meshpipeline.cad.repair_v4.ops.split import body_scope


def test_touching_bodies_without_shared_topology_stay_out_of_the_split() -> None:
    # bodies 1..4; body 2 owns the targets; nothing is shared (the bodies only touch, as in 80c009cb7456)
    assert body_scope({2}, [], 4) == {2}


def test_bodies_sharing_an_edge_or_vertex_are_split_together_transitively() -> None:
    # 2 shares an edge with 3, 3 a vertex with 5; 1 and 4 stand apart
    assert body_scope({2}, [{2, 3}, {3, 5}], 6) == {2, 3, 5}


def test_a_shared_group_not_reaching_the_owners_is_ignored() -> None:
    assert body_scope({1}, [{3, 4}], 4) == {1}


def test_scope_of_every_body_means_split_the_whole_part() -> None:
    assert body_scope({1}, [{1, 2}], 2) is None
    assert body_scope({1, 2, 3}, [], 3) is None


def test_no_owner_means_split_the_whole_part() -> None:
    # a target face outside every solid (a free shell): there is no body to scope to
    assert body_scope(set(), [{1, 2}], 3) is None
