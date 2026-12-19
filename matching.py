"""Constraint-aware Secret Santa solver, feasibility diagnostics, commitments,
and zero-leak post-draw repair (dropout splice & late-joiner insertion).
"""
from __future__ import annotations

import hashlib
import secrets
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

Edge = Tuple[str, str]


class InfeasibleDrawError(ValueError):
    """Raised when no valid Secret Santa assignment satisfies the rules."""

    def __init__(self, message: str, diagnosis: Optional[Dict[str, object]] = None):
        super().__init__(message)
        self.diagnosis = diagnosis or {}


def normalize_exclusions(
    participant_ids: Sequence[str],
    exclusions: Iterable[Dict[str, object]],
) -> Set[Edge]:
    """Expand exclusion rule dicts into directed forbidden (giver_id, receiver_id) edges."""
    valid = set(participant_ids)
    forbidden: Set[Edge] = set()
    for rule in exclusions:
        g = str(rule.get("giver_id", ""))
        r = str(rule.get("receiver_id", ""))
        if g not in valid or r not in valid or g == r:
            continue
        forbidden.add((g, r))
        if rule.get("bidirectional", True):
            forbidden.add((r, g))
    return forbidden


def build_allowed_graph(
    participant_ids: Sequence[str],
    forbidden: Set[Edge],
) -> Dict[str, List[str]]:
    """Map each giver to all allowed receivers (excluding self and forbidden edges)."""
    return {
        g: [r for r in participant_ids if r != g and (g, r) not in forbidden]
        for g in participant_ids
    }


def edge_commitment(event_id: str, giver_id: str, receiver_id: str, salt: str) -> str:
    """Compute a tamper-evident salted SHA-256 commitment for a single assignment edge."""
    payload = f"{event_id}:{giver_id}:{receiver_id}:{salt}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def draw_commitment(commitments: Iterable[str]) -> str:
    """Compute an aggregate Merkle-style SHA-256 root over sorted edge commitments."""
    canonical = "|".join(sorted(commitments)).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def solve_matching(
    participant_ids: Sequence[str],
    forbidden: Set[Edge],
    no_mutual_swaps: bool = True,
    fixed_edges: Optional[Dict[str, str]] = None,
    rng: Optional[secrets.SystemRandom] = None,
) -> Dict[str, str]:
    """Find a valid Secret Santa bijection using MRV backtracking + forward checking.

    Guarantees a solution whenever one exists (no retry-limit failure like naive
    shuffle loops). Respects directed exclusions, optional 2-cycle prohibition,
    and optional frozen edges (used by minimal-disruption post-draw repair).
    """
    ids = list(participant_ids)
    n = len(ids)
    if n < 2:
        raise InfeasibleDrawError("At least 2 participants are required.")
    enforce_no_mutual = bool(no_mutual_swaps and n >= 3)
    rng = rng or secrets.SystemRandom()

    allowed = build_allowed_graph(ids, forbidden)
    assigned: Dict[str, str] = {}
    used_receivers: Set[str] = set()

    if fixed_edges:
        for g, r in fixed_edges.items():
            if g not in allowed or r not in allowed or g == r:
                raise InfeasibleDrawError("Fixed edge references invalid participant.")
            if (g, r) in forbidden:
                raise InfeasibleDrawError("Fixed edge violates an exclusion rule.")
            if r in used_receivers:
                raise InfeasibleDrawError("Fixed edges assign the same receiver twice.")
            if enforce_no_mutual and assigned.get(r) == g:
                raise InfeasibleDrawError("Fixed edges contain a forbidden 2-person swap.")
            assigned[g] = r
            used_receivers.add(r)

    unassigned_givers = [g for g in ids if g not in assigned]
    unassigned_receivers = [r for r in ids if r not in used_receivers]

    def candidates_for(g: str) -> List[str]:
        opts = [
            r
            for r in allowed[g]
            if r not in used_receivers
            and (not enforce_no_mutual or assigned.get(r) != g)
        ]
        return opts

    def forward_check_ok() -> bool:
        # Every remaining giver must have >= 1 candidate.
        giver_options: Dict[str, int] = {}
        recv_supply: Dict[str, int] = {r: 0 for r in unassigned_receivers if r not in used_receivers}
        for g in unassigned_givers:
            if g in assigned:
                continue
            opts = candidates_for(g)
            if not opts:
                return False
            giver_options[g] = len(opts)
            for r in opts:
                if r in recv_supply:
                    recv_supply[r] += 1
        # Every remaining receiver must still be reachable by >= 1 unassigned giver.
        for count in recv_supply.values():
            if count == 0:
                return False
        return True

    def backtrack() -> bool:
        remaining = [g for g in unassigned_givers if g not in assigned]
        if not remaining:
            return True

        # MRV heuristic: choose the most constrained giver first.
        best_g = None
        best_opts: List[str] = []
        for g in remaining:
            opts = candidates_for(g)
            if not opts:
                return False
            if best_g is None or len(opts) < len(best_opts):
                best_g = g
                best_opts = opts
                if len(best_opts) == 1:
                    break

        assert best_g is not None
        rng.shuffle(best_opts)
        for r in best_opts:
            assigned[best_g] = r
            used_receivers.add(r)
            if forward_check_ok() and backtrack():
                return True
            del assigned[best_g]
            used_receivers.remove(r)
        return False

    if not forward_check_ok() or not backtrack():
        raise InfeasibleDrawError("No valid Secret Santa draw satisfies all current rules.")

    return assigned


def _validate_solution(
    ids: Sequence[str],
    assignments: Dict[str, str],
    forbidden: Set[Edge],
    no_mutual_swaps: bool,
) -> bool:
    id_set = set(ids)
    if set(assignments.keys()) != id_set or set(assignments.values()) != id_set:
        return False
    enforce_no_mutual = bool(no_mutual_swaps and len(ids) >= 3)
    for g, r in assignments.items():
        if g == r or (g, r) in forbidden:
            return False
        if enforce_no_mutual and assignments.get(r) == g:
            return False
    return True


def diagnose_feasibility(
    participant_ids: Sequence[str],
    exclusions: Sequence[Dict[str, object]],
    names_by_id: Optional[Dict[str, str]] = None,
    no_mutual_swaps: bool = True,
    min_participants: int = 3,
) -> Dict[str, object]:
    """Check whether a valid draw exists without revealing any assignment.

    Provides bottleneck analysis and minimal single-rule relaxation hints when
    the current exclusion set makes a draw impossible.
    """
    ids = list(participant_ids)
    n = len(ids)
    names = names_by_id or {pid: pid for pid in ids}
    forbidden = normalize_exclusions(ids, exclusions)
    allowed = build_allowed_graph(ids, forbidden)

    in_degree: Dict[str, int] = {pid: 0 for pid in ids}
    for g, targets in allowed.items():
        for r in targets:
            in_degree[r] += 1

    out_degrees = [len(allowed[pid]) for pid in ids] or [0]
    in_degrees = [in_degree[pid] for pid in ids] or [0]
    min_out = min(out_degrees)
    min_in = min(in_degrees)

    bottlenecks = []
    for pid in ids:
        out_d = len(allowed[pid])
        in_d = in_degree[pid]
        if out_d <= 1 or in_d <= 1:
            bottlenecks.append({
                "id": pid,
                "name": names.get(pid, pid),
                "can_gift_count": out_d,
                "can_receive_from_count": in_d,
            })
    bottlenecks.sort(key=lambda item: (item["can_gift_count"] + item["can_receive_from_count"], item["name"]))

    base: Dict[str, object] = {
        "participant_count": n,
        "rule_count": len(exclusions),
        "no_mutual_swaps": bool(no_mutual_swaps),
        "min_out_degree": min_out,
        "min_in_degree": min_in,
        "bottlenecks": bottlenecks[:5],
        "relaxation_hints": [],
    }

    if n < min_participants:
        base.update({
            "feasible": False,
            "status": "need_people",
            "summary": f"Need at least {min_participants} active participants ({min_participants - n} more to go).",
        })
        return base

    try:
        solve_matching(ids, forbidden, no_mutual_swaps=no_mutual_swaps)
        tightness = "tight" if (min_out <= 1 or min_in <= 1) else ("balanced" if min_out == 2 else "healthy")
        base.update({
            "feasible": True,
            "status": tightness,
            "summary": (
                "Valid draw exists, though the graph is tight — adding one more rule may block it."
                if tightness == "tight"
                else "Valid draw guaranteed with current rules."
            ),
        })
        return base
    except InfeasibleDrawError:
        pass

    hints: List[str] = []
    # Check if simply relaxing mutual-swap prohibition fixes it.
    if no_mutual_swaps and n >= 3:
        try:
            solve_matching(ids, forbidden, no_mutual_swaps=False)
            hints.append("Turning off 'No mutual 2-person swaps' makes a valid draw possible.")
        except InfeasibleDrawError:
            pass

    # Check removing each single rule.
    for idx, rule in enumerate(exclusions):
        reduced = [r for j, r in enumerate(exclusions) if j != idx]
        reduced_forbidden = normalize_exclusions(ids, reduced)
        try:
            solve_matching(ids, reduced_forbidden, no_mutual_swaps=no_mutual_swaps)
            g_name = names.get(str(rule.get("giver_id")), "Participant")
            r_name = names.get(str(rule.get("receiver_id")), "Participant")
            arrow = "↔" if rule.get("bidirectional", True) else "→"
            hints.append(f"Removing rule ({g_name} {arrow} {r_name}) restores a valid draw.")
            if len(hints) >= 3:
                break
        except InfeasibleDrawError:
            continue

    if not hints:
        if any(b["can_gift_count"] == 0 for b in bottlenecks):
            hints.append("At least one participant has zero eligible recipients — remove rules affecting them or add more people.")
        else:
            hints.append("Multiple exclusion rules conflict — relax 2+ rules or invite another participant.")

    base.update({
        "feasible": False,
        "status": "impossible",
        "summary": "No valid Secret Santa draw exists under the current rules.",
        "relaxation_hints": hints,
    })
    return base


def _minimal_repair(
    ids: Sequence[str],
    preserved_candidates: List[Edge],
    forbidden: Set[Edge],
    no_mutual_swaps: bool,
    rng: secrets.SystemRandom,
) -> Tuple[Dict[str, str], int]:
    """Find a valid matching preserving as many existing edges as possible.

    Returns (new_assignments, num_extra_edges_broken).
    """
    m = len(preserved_candidates)
    # Try breaking k = 0, 1, 2, ... preserved edges (capped combinatorially for safety).
    # For small k (0, 1, 2) we do exact search; beyond that we greedily relax.
    if m == 0:
        return solve_matching(ids, forbidden, no_mutual_swaps=no_mutual_swaps, rng=rng), 0

    # k = 0
    try:
        sol = solve_matching(
            ids, forbidden, no_mutual_swaps=no_mutual_swaps,
            fixed_edges=dict(preserved_candidates), rng=rng,
        )
        return sol, 0
    except InfeasibleDrawError:
        pass

    # k = 1 (exact — fast O(m))
    indices = list(range(m))
    rng.shuffle(indices)
    for drop_i in indices:
        fixed = {g: r for idx, (g, r) in enumerate(preserved_candidates) if idx != drop_i}
        try:
            sol = solve_matching(
                ids, forbidden, no_mutual_swaps=no_mutual_swaps,
                fixed_edges=fixed, rng=rng,
            )
            return sol, 1
        except InfeasibleDrawError:
            continue

    # k = 2 (bounded exact check up to 120 pairs)
    if m <= 16:
        checked = 0
        for a in range(m):
            for b in range(a + 1, m):
                checked += 1
                if checked > 120:
                    break
                fixed = {
                    g: r for idx, (g, r) in enumerate(preserved_candidates)
                    if idx != a and idx != b
                }
                try:
                    sol = solve_matching(
                        ids, forbidden, no_mutual_swaps=no_mutual_swaps,
                        fixed_edges=fixed, rng=rng,
                    )
                    return sol, 2
                except InfeasibleDrawError:
                    continue

    # Progressive stochastic relaxation for larger/tighter graphs.
    for keep_ratio in (0.7, 0.5, 0.3, 0.15):
        keep_count = max(1, int(m * keep_ratio))
        for _ in range(12):
            sample = rng.sample(preserved_candidates, keep_count)
            try:
                sol = solve_matching(
                    ids, forbidden, no_mutual_swaps=no_mutual_swaps,
                    fixed_edges=dict(sample), rng=rng,
                )
                return sol, m - keep_count
            except InfeasibleDrawError:
                continue

    # Final full re-solve (never reveals pairings; minimizes only when possible).
    sol = solve_matching(ids, forbidden, no_mutual_swaps=no_mutual_swaps, rng=rng)
    return sol, m


def repair_after_dropout(
    remaining_ids: Sequence[str],
    current_assignments: Dict[str, str],
    dropped_id: str,
    exclusions: Sequence[Dict[str, object]],
    no_mutual_swaps: bool = True,
    rng: Optional[secrets.SystemRandom] = None,
) -> Dict[str, object]:
    """Repair Secret Santa assignments after a participant drops out post-draw.

    First attempts a zero-leak O(1) cycle splice: if A -> B -> C and B drops out,
    splice directly to A -> C so ONLY A's assignment changes and nobody else is
    affected or revealed. Falls back to minimal-disruption repair if A -> C
    violates an exclusion rule or creates a forbidden 2-cycle.
    """
    ids = list(remaining_ids)
    n = len(ids)
    if n < 2:
        raise InfeasibleDrawError("Cannot repair draw with fewer than 2 remaining participants.")
    rng = rng or secrets.SystemRandom()
    forbidden = normalize_exclusions(ids, exclusions)

    # Identify who gave to dropped_id and who dropped_id gave to.
    giver_of_dropped = None
    for g, r in current_assignments.items():
        if r == dropped_id:
            giver_of_dropped = g
            break
    receiver_of_dropped = current_assignments.get(dropped_id)

    preserved: Dict[str, str] = {
        g: r
        for g, r in current_assignments.items()
        if g != dropped_id and r != dropped_id and g in ids and r in ids
    }

    relaxed_mutual = False

    # Step 1: Try direct O(1) cycle splice (A -> B -> C becomes A -> C).
    if giver_of_dropped in ids and receiver_of_dropped in ids and giver_of_dropped != receiver_of_dropped:
        spliced = dict(preserved)
        spliced[giver_of_dropped] = receiver_of_dropped
        # Special case: dropping from 3 -> 2 participants always creates a mutual swap.
        if n == 2 and no_mutual_swaps and _validate_solution(ids, spliced, forbidden, no_mutual_swaps=False):
            return {
                "assignments": spliced,
                "strategy": "mutual_swap_fallback",
                "changed_givers": [giver_of_dropped],
                "unchanged_count": 1,
                "total_count": 2,
                "relaxed_mutual_swap": True,
                "note": "Only 2 people remain, so mutual swap was allowed automatically. Add a friend anytime to expand.",
            }
        if _validate_solution(ids, spliced, forbidden, no_mutual_swaps=no_mutual_swaps):
            return {
                "assignments": spliced,
                "strategy": "direct_splice",
                "changed_givers": [giver_of_dropped],
                "unchanged_count": n - 1,
                "total_count": n,
                "relaxed_mutual_swap": False,
                "note": "Direct cycle splice: only 1 giver's assignment was updated; all others stayed identical.",
            }

    # Step 2: Minimal-disruption repair keeping as many surviving edges as possible.
    preserved_list = list(preserved.items())
    try:
        repaired, _ = _minimal_repair(ids, preserved_list, forbidden, no_mutual_swaps=no_mutual_swaps, rng=rng)
    except InfeasibleDrawError:
        if n == 2 and no_mutual_swaps:
            repaired, _ = _minimal_repair(ids, preserved_list, forbidden, no_mutual_swaps=False, rng=rng)
            relaxed_mutual = True
        else:
            raise InfeasibleDrawError(
                "Removing this participant makes the remaining rules impossible to satisfy. "
                "Relax an exclusion rule before removing them."
            )

    changed = [g for g in ids if current_assignments.get(g) != repaired.get(g)]
    return {
        "assignments": repaired,
        "strategy": "mutual_swap_fallback" if relaxed_mutual else "minimal_repair",
        "changed_givers": changed,
        "unchanged_count": n - len(changed),
        "total_count": n,
        "relaxed_mutual_swap": relaxed_mutual,
        "note": (
            f"Minimal-disruption repair: {len(changed)} giver(s) updated while keeping "
            f"{n - len(changed)} assignment(s) unchanged."
        ),
    }


def insert_late_joiner(
    existing_ids: Sequence[str],
    current_assignments: Dict[str, str],
    new_id: str,
    exclusions: Sequence[Dict[str, object]],
    no_mutual_swaps: bool = True,
    rng: Optional[secrets.SystemRandom] = None,
) -> Dict[str, object]:
    """Insert a late participant into an active draw with minimal disruption.

    Tries to splice A -> C into A -> new_id -> C so ONLY 1 existing giver (A)
    changes and nobody else is disturbed or revealed.
    """
    all_ids = list(existing_ids) + [new_id]
    n = len(all_ids)
    rng = rng or secrets.SystemRandom()
    forbidden = normalize_exclusions(all_ids, exclusions)

    candidates = list(current_assignments.items())
    rng.shuffle(candidates)

    # Step 1: O(1) splice into any valid existing edge.
    for u, v in candidates:
        if u not in existing_ids or v not in existing_ids:
            continue
        if (u, new_id) in forbidden or (new_id, v) in forbidden:
            continue
        spliced = dict(current_assignments)
        spliced[u] = new_id
        spliced[new_id] = v
        if _validate_solution(all_ids, spliced, forbidden, no_mutual_swaps=no_mutual_swaps):
            return {
                "assignments": spliced,
                "strategy": "direct_splice",
                "changed_givers": [u, new_id],
                "existing_givers_changed": 1,
                "unchanged_count": len(existing_ids) - 1,
                "total_count": n,
                "note": "Late joiner spliced cleanly: only 1 existing giver's assignment changed.",
            }

    # Step 2: Minimal-disruption repair.
    preserved_list = list(current_assignments.items())
    repaired, _ = _minimal_repair(all_ids, preserved_list, forbidden, no_mutual_swaps=no_mutual_swaps, rng=rng)
    existing_changed = [g for g in existing_ids if current_assignments.get(g) != repaired.get(g)]
    return {
        "assignments": repaired,
        "strategy": "minimal_repair",
        "changed_givers": existing_changed + [new_id],
        "existing_givers_changed": len(existing_changed),
        "unchanged_count": len(existing_ids) - len(existing_changed),
        "total_count": n,
        "note": (
            f"Minimal-disruption insert: {len(existing_changed)} existing giver(s) updated; "
            f"{len(existing_ids) - len(existing_changed)} unchanged."
        ),
    }
