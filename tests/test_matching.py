import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from matching import (
    InfeasibleDrawError,
    diagnose_feasibility,
    draw_commitment,
    edge_commitment,
    insert_late_joiner,
    normalize_exclusions,
    repair_after_dropout,
    solve_matching,
)


def test_solve_matching_respects_exclusions_and_no_mutual_swaps():
    ids = ["A", "B", "C", "D", "E"]
    rules = [
        {"giver_id": "A", "receiver_id": "B", "bidirectional": True},
        {"giver_id": "C", "receiver_id": "D", "bidirectional": False},
    ]
    forbidden = normalize_exclusions(ids, rules)
    rng = random.Random(42)

    for _ in range(30):
        match = solve_matching(ids, forbidden, no_mutual_swaps=True, rng=rng)
        assert set(match.keys()) == set(ids)
        assert set(match.values()) == set(ids)
        for g, r in match.items():
            assert g != r
            assert (g, r) not in forbidden
            assert match[r] != g  # no 2-cycles


def test_diagnose_feasibility_gives_actionable_relaxation_hint():
    ids = ["A", "B", "C", "D"]
    names = {k: k for k in ids}
    # A cannot gift B or C => forces A <-> D (2-cycle). Removing 1 rule restores feasibility!
    rules = [
        {"giver_id": "A", "receiver_id": "B", "bidirectional": True},
        {"giver_id": "A", "receiver_id": "C", "bidirectional": True},
    ]
    diag = diagnose_feasibility(ids, rules, names_by_id=names, no_mutual_swaps=True)
    assert diag["feasible"] is False
    assert diag["status"] == "impossible"
    assert len(diag["relaxation_hints"]) >= 1
    assert any("Removing rule" in h for h in diag["relaxation_hints"])


def test_diagnose_detects_zero_degree_participant():
    ids = ["A", "B", "C", "D"]
    names = {k: k for k in ids}
    rules = [
        {"giver_id": "A", "receiver_id": "B", "bidirectional": True},
        {"giver_id": "A", "receiver_id": "C", "bidirectional": True},
        {"giver_id": "A", "receiver_id": "D", "bidirectional": True},
    ]
    diag = diagnose_feasibility(ids, rules, names_by_id=names, no_mutual_swaps=True)
    assert diag["feasible"] is False
    assert any("zero eligible recipients" in h for h in diag["relaxation_hints"])


def test_diagnose_detects_no_mutual_swaps_bottleneck():
    ids = ["A", "B", "C", "D"]
    names = {k: k for k in ids}
    # Force only 2-cycles (A<->B, C<->D) by blocking cross pairs.
    rules = [
        {"giver_id": "A", "receiver_id": "C", "bidirectional": True},
        {"giver_id": "A", "receiver_id": "D", "bidirectional": True},
        {"giver_id": "B", "receiver_id": "C", "bidirectional": True},
        {"giver_id": "B", "receiver_id": "D", "bidirectional": True},
    ]
    diag_strict = diagnose_feasibility(ids, rules, names_by_id=names, no_mutual_swaps=True)
    assert diag_strict["feasible"] is False
    assert any("mutual 2-person swaps" in h for h in diag_strict["relaxation_hints"])

    diag_loose = diagnose_feasibility(ids, rules, names_by_id=names, no_mutual_swaps=False)
    assert diag_loose["feasible"] is True


def test_direct_cycle_splice_after_dropout_updates_only_one_giver():
    current = {"A": "B", "B": "C", "C": "D", "D": "A"}
    remaining = ["A", "C", "D"]
    result = repair_after_dropout(remaining, current, dropped_id="B", exclusions=[], no_mutual_swaps=True)

    assert result["strategy"] == "direct_splice"
    assert result["changed_givers"] == ["A"]
    assert result["unchanged_count"] == 2
    assert result["assignments"]["A"] == "C"
    assert result["assignments"]["C"] == "D"
    assert result["assignments"]["D"] == "A"


def test_constrained_dropout_falls_back_to_minimal_repair():
    # A->B->C->D->E->A, but A is NOT allowed to gift C!
    current = {"A": "B", "B": "C", "C": "D", "D": "E", "E": "A"}
    remaining = ["A", "C", "D", "E"]
    rules = [{"giver_id": "A", "receiver_id": "C", "bidirectional": True}]

    result = repair_after_dropout(remaining, current, dropped_id="B", exclusions=rules, no_mutual_swaps=True)
    new_map = result["assignments"]

    assert result["strategy"] == "minimal_repair"
    assert set(new_map.keys()) == set(remaining)
    assert set(new_map.values()) == set(remaining)
    assert new_map["A"] != "C"
    assert new_map["C"] != "A"
    for g, r in new_map.items():
        assert g != r
        assert new_map[r] != g
    # With A <-> C forbidden and no 2-cycles on 4 nodes, A and C must sit opposite;
    # mathematically at most 1 of {C->D, D->E, E->A} can be preserved.
    assert result["unchanged_count"] == 1


def test_dropout_from_three_to_two_falls_back_gracefully():
    current = {"A": "B", "B": "C", "C": "A"}
    result = repair_after_dropout(["A", "C"], current, dropped_id="B", exclusions=[], no_mutual_swaps=True)
    assert result["relaxed_mutual_swap"] is True
    assert result["assignments"] == {"A": "C", "C": "A"}


def test_late_joiner_splices_cleanly_changing_only_one_existing_giver():
    existing = ["A", "B", "C", "D"]
    current = {"A": "B", "B": "C", "C": "D", "D": "A"}
    result = insert_late_joiner(existing, current, new_id="E", exclusions=[], no_mutual_swaps=True)

    assert result["strategy"] == "direct_splice"
    assert result["existing_givers_changed"] == 1
    assert result["unchanged_count"] == 3
    m = result["assignments"]
    assert set(m.keys()) == {"A", "B", "C", "D", "E"}
    assert set(m.values()) == {"A", "B", "C", "D", "E"}
    for g, r in m.items():
        assert g != r
        assert m[r] != g


def test_dropout_impossible_raises_clean_error():
    current = {"A": "B", "B": "C", "C": "D", "D": "A"}
    rules = [
        {"giver_id": "A", "receiver_id": "C", "bidirectional": True},
        {"giver_id": "A", "receiver_id": "D", "bidirectional": True},
    ]
    with pytest.raises(InfeasibleDrawError):
        repair_after_dropout(["A", "C", "D"], current, dropped_id="B", exclusions=rules, no_mutual_swaps=True)


def test_commitments_are_deterministic_and_order_independent():
    c1 = edge_commitment("EV1", "A", "B", "salt1")
    c2 = edge_commitment("EV1", "B", "A", "salt2")
    assert c1 != c2
    assert draw_commitment([c1, c2]) == draw_commitment([c2, c1])
