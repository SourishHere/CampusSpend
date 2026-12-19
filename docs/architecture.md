# Architecture & WinterHacks Demo Guide

## 1. DynamoDB Single-Table Design (`storage.py`)

Table: `SecretSantaTable` (`PAY_PER_REQUEST`, PITR enabled, SSE enabled)
Keys: `PK` (String, Hash), `SK` (String, Range)

| Entity | `PK` | `SK` | Purpose |
|---|---|---|---|
| Event metadata | `EVENT#<eid>` | `META` | Budget, currency, dates, `drawn`, `draw_version`, `draw_commitment`, `host_hash` |
| Participant | `EVENT#<eid>` | `PART#<pid>` | Profile, wishlist, tags, avoid, `gift_status`, `reassigned_notice`, `active` |
| Name uniqueness lock | `EVENT#<eid>` | `NAME#<lower_name>` | Prevents duplicate active names atomically via `ConditionExpression` |
| Exclusion rule | `EVENT#<eid>` | `EXCL#<rule_id>` | Directed or bidirectional off-limits pair |
| Assignment edge | `EVENT#<eid>` | `ASSIGN#<giver_id>` | `receiver_id`, `salt`, `commitment` (hidden from host until Reveal Party) |
| Elf Q&A message | `EVENT#<eid>` | `MSG#<gid>#<rid>#<iso>#<id>` | Anonymous two-way chat strictly bound to `(giver_id, receiver_id)` |
| Audit entry | `EVENT#<eid>` | `AUDIT#<iso>#<id>` | Minimal non-spoiler audit log (strategy, counts, commitment prefixes) |
| Notification outbox | `EVENT#<eid>` | `NOTIF#<iso>#<id>` | SES delivery record or local preview outbox |

### Atomic Operations
- Initial draw, dropout repair, and late-joiner splicing all execute inside `TransactWriteItems` guarded by `ConditionExpression="draw_version = :expected_version"`. Two concurrent organiser clicks cannot corrupt the graph.
- When using SQLite locally, the same atomicity is guaranteed with `BEGIN IMMEDIATE` transactions and a partial unique index `idx_active_part_name ON participants(event_id, LOWER(name)) WHERE active = 1`.

---

## 2. How Zero-Leak Dropout Repair Works (`matching.py`)

Suppose the locked draw contains the cycle `A → B → C → D → A`, and **B drops out**:
1. **Direct O(1) Cycle Splice:** Try replacing `A → B` and `B → C` with **`A → C`**.
   - If valid (no self-edge, no exclusion rule broken, no forbidden 2-cycle), **only `A` changes**.
   - `C → D` and `D → A` keep the **exact same recipient, salt, and SHA-256 commitment**.
2. **Minimal-Disruption Repair Fallback:** If `A → C` violates an exclusion rule (say `A ↔ C` are roommates), the solver searches by freezing the maximum number of surviving edges (`k = 0, 1, 2, ...` broken edges) and invokes MRV backtracking on the remainder.
3. **Zero-Leak Reporting:** The organiser receives only:
   - `strategy`: `"direct_splice"` or `"minimal_repair"`
   - `changed_givers_count` & `unchanged_count`
   - `commitment_before` & `commitment_after`
   - **Never** which participant changed or who gifts whom.

Only the affected giver sees a quiet banner on next sign-in: *"Someone dropped out or joined late, so your assignment was privately updated."*

---

## 3. Ready-to-Record 2:45 Demo Video Script (WinterHacks)

> Target: under 3 minutes, crisp narration, zero filler, show the **hard part working live**!

1. **0:00–0:20 — Hook & Problem**
   - *"Friend groups across Indian cities run Secret Santa every December — and it always breaks in two ways: off-limits pairs like roommates/couples, and someone dropping out after the draw, forcing a full spoiled redraw."*
   - Show landing page of **Secret Santa, Sorted**.

2. **0:20–0:55 — Create Exchange, Multi-City Join & QR**
   - Create an exchange (`₹600`, ship-by date, *No mutual 2-person swaps* enabled).
   - Click **QR Invite** — highlight pure-Python server-generated SVG QR (no 3rd-party API leak!).
   - Show 4–5 participants (`Ava`, `Ben`, `Chris`, `Dee`, `Eve`) joined across cities with tags + allergies (`avoid: coffee, wool`).

3. **0:55–1:30 — The Hard Part #1: Impossible Rules Diagnostic & Valid Draw**
   - Open **Rules & Solver** tab. Add rules that force a 2-cycle (`Ava ↔ Ben`, `Ava ↔ Chris`).
   - Show the **Impossible** banner + automatic hint: *"Removing rule (Ava ↔ Ben) restores a valid draw."*
   - Remove one rule → badge flips to **Healthy** → click **Draw Secret Santa** (confetti!).
   - Point out **organiser still cannot see any pairings**, only the **SHA-256 draw commitment**.

4. **1:30–2:15 — The Hard Part #2: Zero-Leak Dropout Repair & Late Join**
   - In Ben's incognito window, show Ava's/Ben's assignment.
   - As organiser, click **Dropout repair** on `Ben`.
   - Show **Proof & Logs** tab: `strategy: direct_splice`, **1 giver updated, 3 untouched**, before/after SHA-256 hashes — zero names leaked!
   - Switch to the affected giver's tab: show the blue **Quiet update** banner and click **Verify my edge locally** (WebCrypto SHA-256 verified!).
   - Splice in late joiner `Finn` (`existing_givers_changed: 1`).

5. **2:15–2:35 — Festive Depth**
   - Unwrap gift → **Gift Concierge** (5 ₹600 ideas respecting allergies & cross-city shipping) → send an **Anonymous Elf Q&A** question → mark **Shipped** → toggle **Grand Reveal Party**.

6. **2:35–2:45 — AWS Architecture Close**
   - Briefly show `infra/template.yaml` (API Gateway HTTP API + Lambda + single-table DynamoDB with `TransactWriteItems` + optional SES/Bedrock) and LocalStack support.
   - *"23 automated tests passing, stateless on AWS, zero leaked secrets. Happy holidays!"*
