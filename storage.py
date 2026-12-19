"""Dual persistence layer for Secret Santa, Sorted.

- SQLiteStore (default for local dev, single-node Docker, and pytest):
  Uses WAL mode, BEGIN IMMEDIATE write locks, foreign keys, and a partial unique
  index on active participant names (case-insensitive) so removed names can rejoin.
- DynamoDBStore (stateless AWS serverless / multi-worker production & LocalStack):
  Single-table design (PK, SK) using atomic TransactWriteItems and condition checks.
"""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple


class ConflictError(RuntimeError):
    """Raised on duplicate names, concurrent draw conflicts, or state violations."""


class NotFoundError(LookupError):
    """Raised when an event, participant, or rule does not exist."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_tags(raw: object) -> List[str]:
    if isinstance(raw, list):
        return [str(x).strip().lower() for x in raw if str(x).strip()]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x).strip().lower() for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            return [x.strip().lower() for x in raw.split(",") if x.strip()]
    return []


def _normalize_float(val: object) -> float:
    if isinstance(val, Decimal):
        return float(val)
    return float(val)


def _clean_item(obj: object) -> object:
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    if isinstance(obj, dict):
        return {k: _clean_item(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean_item(x) for x in obj]
    return obj


class SQLiteStore:
    """Thread-safe local SQLite repository with strict transactional integrity."""

    backend = "sqlite"

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def conn(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.db_path, timeout=15, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=15000")
        try:
            c.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise
        finally:
            c.close()

    def _ensure_column(self, c: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        cols = {row["name"] for row in c.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def init_schema(self) -> None:
        with self.conn(immediate=True) as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    host_name TEXT NOT NULL DEFAULT 'Organiser',
                    host_email TEXT NOT NULL DEFAULT '',
                    budget REAL NOT NULL,
                    currency TEXT NOT NULL DEFAULT '₹',
                    city TEXT NOT NULL DEFAULT '',
                    shipping_deadline TEXT NOT NULL DEFAULT '',
                    exchange_date TEXT NOT NULL DEFAULT '',
                    no_mutual_swaps INTEGER NOT NULL DEFAULT 1,
                    drawn INTEGER NOT NULL DEFAULT 0,
                    reveal_party INTEGER NOT NULL DEFAULT 0,
                    draw_commitment TEXT NOT NULL DEFAULT '',
                    draw_version INTEGER NOT NULL DEFAULT 0,
                    created TEXT NOT NULL,
                    host_hash TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS participants (
                    id TEXT PRIMARY KEY,
                    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
                    name TEXT NOT NULL,
                    email TEXT NOT NULL DEFAULT '',
                    city TEXT NOT NULL DEFAULT '',
                    shipping_note TEXT NOT NULL DEFAULT '',
                    pin_hash TEXT NOT NULL,
                    wishlist TEXT NOT NULL DEFAULT '',
                    wishlist_tags TEXT NOT NULL DEFAULT '[]',
                    avoid TEXT NOT NULL DEFAULT '',
                    wishlist_link TEXT NOT NULL DEFAULT '',
                    gift_status TEXT NOT NULL DEFAULT 'not_started',
                    reassigned_notice INTEGER NOT NULL DEFAULT 0,
                    reassigned_at TEXT NOT NULL DEFAULT '',
                    unwrap_seen INTEGER NOT NULL DEFAULT 0,
                    santa_guess_id TEXT NOT NULL DEFAULT '',
                    active INTEGER NOT NULL DEFAULT 1,
                    created TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS exclusions (
                    id TEXT PRIMARY KEY,
                    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
                    giver_id TEXT NOT NULL REFERENCES participants(id) ON DELETE CASCADE,
                    receiver_id TEXT NOT NULL REFERENCES participants(id) ON DELETE CASCADE,
                    bidirectional INTEGER NOT NULL DEFAULT 1,
                    reason TEXT NOT NULL DEFAULT '',
                    created TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS assignments (
                    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
                    giver_id TEXT NOT NULL REFERENCES participants(id),
                    receiver_id TEXT NOT NULL REFERENCES participants(id),
                    salt TEXT NOT NULL DEFAULT '',
                    commitment TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (event_id, giver_id),
                    UNIQUE (event_id, receiver_id)
                );

                CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY,
                    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
                    giver_id TEXT NOT NULL REFERENCES participants(id),
                    receiver_id TEXT NOT NULL REFERENCES participants(id),
                    sender_role TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS audit_logs (
                    id TEXT PRIMARY KEY,
                    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
                    action TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    meta TEXT NOT NULL DEFAULT '{}',
                    created TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS notifications (
                    id TEXT PRIMARY KEY,
                    event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
                    recipient_email TEXT NOT NULL DEFAULT '',
                    subject TEXT NOT NULL,
                    body_preview TEXT NOT NULL,
                    channel TEXT NOT NULL DEFAULT 'local_preview',
                    created TEXT NOT NULL
                );
                """
            )
            # Migrate older MVP databases safely if present.
            event_cols = [
                ("host_name", "TEXT NOT NULL DEFAULT 'Organiser'"),
                ("host_email", "TEXT NOT NULL DEFAULT ''"),
                ("currency", "TEXT NOT NULL DEFAULT '₹'"),
                ("city", "TEXT NOT NULL DEFAULT ''"),
                ("shipping_deadline", "TEXT NOT NULL DEFAULT ''"),
                ("exchange_date", "TEXT NOT NULL DEFAULT ''"),
                ("no_mutual_swaps", "INTEGER NOT NULL DEFAULT 1"),
                ("reveal_party", "INTEGER NOT NULL DEFAULT 0"),
                ("draw_commitment", "TEXT NOT NULL DEFAULT ''"),
                ("draw_version", "INTEGER NOT NULL DEFAULT 0"),
            ]
            for col, defn in event_cols:
                self._ensure_column(c, "events", col, defn)

            part_cols = [
                ("email", "TEXT NOT NULL DEFAULT ''"),
                ("city", "TEXT NOT NULL DEFAULT ''"),
                ("shipping_note", "TEXT NOT NULL DEFAULT ''"),
                ("wishlist_tags", "TEXT NOT NULL DEFAULT '[]'"),
                ("avoid", "TEXT NOT NULL DEFAULT ''"),
                ("wishlist_link", "TEXT NOT NULL DEFAULT ''"),
                ("gift_status", "TEXT NOT NULL DEFAULT 'not_started'"),
                ("reassigned_notice", "INTEGER NOT NULL DEFAULT 0"),
                ("reassigned_at", "TEXT NOT NULL DEFAULT ''"),
                ("unwrap_seen", "INTEGER NOT NULL DEFAULT 0"),
                ("santa_guess_id", "TEXT NOT NULL DEFAULT ''"),
                ("created", "TEXT NOT NULL DEFAULT ''"),
            ]
            for col, defn in part_cols:
                self._ensure_column(c, "participants", col, defn)

            assign_cols = [
                ("salt", "TEXT NOT NULL DEFAULT ''"),
                ("commitment", "TEXT NOT NULL DEFAULT ''"),
                ("updated_at", "TEXT NOT NULL DEFAULT ''"),
            ]
            for col, defn in assign_cols:
                self._ensure_column(c, "assignments", col, defn)

            c.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_active_part_name "
                "ON participants(event_id, LOWER(name)) WHERE active = 1"
            )
            c.execute(
                "CREATE INDEX IF NOT EXISTS idx_messages_pair "
                "ON messages(event_id, giver_id, receiver_id, created)"
            )

    def _row_to_event(self, row: Optional[sqlite3.Row]) -> Optional[Dict[str, object]]:
        if not row:
            return None
        d = dict(row)
        d["budget"] = _normalize_float(d["budget"])
        d["drawn"] = bool(d["drawn"])
        d["reveal_party"] = bool(d["reveal_party"])
        d["no_mutual_swaps"] = bool(d["no_mutual_swaps"])
        return d

    def _row_to_participant(self, row: Optional[sqlite3.Row]) -> Optional[Dict[str, object]]:
        if not row:
            return None
        d = dict(row)
        d["active"] = bool(d["active"])
        d["reassigned_notice"] = bool(d["reassigned_notice"])
        d["unwrap_seen"] = bool(d["unwrap_seen"])
        d["wishlist_tags"] = _parse_tags(d.get("wishlist_tags"))
        return d

    def create_event(self, event: Dict[str, object]) -> Dict[str, object]:
        eid = str(event["id"])
        created = str(event.get("created") or _now_iso())
        with self.conn(immediate=True) as c:
            if c.execute("SELECT 1 FROM events WHERE id=?", (eid,)).fetchone():
                raise ConflictError("Event code already exists.")
            c.execute(
                """
                INSERT INTO events(
                    id, name, host_name, host_email, budget, currency, city,
                    shipping_deadline, exchange_date, no_mutual_swaps, drawn,
                    reveal_party, draw_commitment, draw_version, created, host_hash
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    eid,
                    event["name"],
                    event.get("host_name", "Organiser"),
                    event.get("host_email", ""),
                    float(event["budget"]),
                    event.get("currency", "₹"),
                    event.get("city", ""),
                    event.get("shipping_deadline", ""),
                    event.get("exchange_date", ""),
                    1 if event.get("no_mutual_swaps", True) else 0,
                    0,
                    0,
                    "",
                    0,
                    created,
                    event["host_hash"],
                ),
            )
        return self.get_event(eid)  # type: ignore[return-value]

    def get_event(self, eid: str) -> Optional[Dict[str, object]]:
        with self.conn() as c:
            row = c.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
        return self._row_to_event(row)

    def update_event(self, eid: str, fields: Dict[str, object]) -> Dict[str, object]:
        allowed = {
            "name", "budget", "currency", "city", "shipping_deadline",
            "exchange_date", "no_mutual_swaps", "reveal_party",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            ev = self.get_event(eid)
            if not ev:
                raise NotFoundError("Event not found.")
            return ev
        set_parts = []
        values = []
        for k, v in updates.items():
            set_parts.append(f"{k}=?")
            if k in ("no_mutual_swaps", "reveal_party"):
                values.append(1 if v else 0)
            else:
                values.append(v)
        values.append(eid)
        with self.conn(immediate=True) as c:
            cur = c.execute(f"UPDATE events SET {', '.join(set_parts)} WHERE id=?", values)
            if not cur.rowcount:
                raise NotFoundError("Event not found.")
        return self.get_event(eid)  # type: ignore[return-value]

    def list_participants(self, eid: str, include_inactive: bool = True) -> List[Dict[str, object]]:
        query = "SELECT * FROM participants WHERE event_id=?"
        if not include_inactive:
            query += " AND active=1"
        query += " ORDER BY active DESC, LOWER(name) ASC"
        with self.conn() as c:
            rows = c.execute(query, (eid,)).fetchall()
        return [self._row_to_participant(r) for r in rows if r]  # type: ignore[misc]

    def get_participant(self, eid: str, pid: str, active_only: bool = True) -> Optional[Dict[str, object]]:
        query = "SELECT * FROM participants WHERE id=? AND event_id=?"
        if active_only:
            query += " AND active=1"
        with self.conn() as c:
            row = c.execute(query, (pid, eid)).fetchone()
        return self._row_to_participant(row)

    def get_participant_by_name(self, eid: str, name: str) -> Optional[Dict[str, object]]:
        with self.conn() as c:
            row = c.execute(
                "SELECT * FROM participants WHERE event_id=? AND LOWER(name)=LOWER(?) AND active=1",
                (eid, name.strip()),
            ).fetchone()
        return self._row_to_participant(row)

    def create_participant(self, participant: Dict[str, object]) -> Dict[str, object]:
        pid = str(participant["id"])
        eid = str(participant["event_id"])
        tags_json = json.dumps(participant.get("wishlist_tags") or [])
        try:
            with self.conn(immediate=True) as c:
                c.execute(
                    """
                    INSERT INTO participants(
                        id, event_id, name, email, city, shipping_note, pin_hash,
                        wishlist, wishlist_tags, avoid, wishlist_link, gift_status,
                        reassigned_notice, reassigned_at, unwrap_seen, santa_guess_id, active, created
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        pid,
                        eid,
                        str(participant["name"]).strip(),
                        str(participant.get("email", "")).strip(),
                        str(participant.get("city", "")).strip(),
                        str(participant.get("shipping_note", "")).strip(),
                        participant["pin_hash"],
                        str(participant.get("wishlist", "")).strip(),
                        tags_json,
                        str(participant.get("avoid", "")).strip(),
                        str(participant.get("wishlist_link", "")).strip(),
                        "not_started",
                        0,
                        "",
                        0,
                        "",
                        1,
                        str(participant.get("created") or _now_iso()),
                    ),
                )
        except sqlite3.IntegrityError:
            raise ConflictError("That participant name is already taken in this event.")
        return self.get_participant(eid, pid, active_only=False)  # type: ignore[return-value]

    def update_participant(self, eid: str, pid: str, fields: Dict[str, object]) -> Dict[str, object]:
        allowed = {
            "email", "city", "shipping_note", "wishlist", "wishlist_tags",
            "avoid", "wishlist_link", "gift_status", "reassigned_notice",
            "reassigned_at", "unwrap_seen", "santa_guess_id", "active",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            p = self.get_participant(eid, pid, active_only=False)
            if not p:
                raise NotFoundError("Participant not found.")
            return p
        parts = []
        vals = []
        for k, v in updates.items():
            parts.append(f"{k}=?")
            if k == "wishlist_tags":
                vals.append(json.dumps(v if isinstance(v, list) else _parse_tags(v)))
            elif k in ("reassigned_notice", "unwrap_seen", "active"):
                vals.append(1 if v else 0)
            else:
                vals.append(v)
        vals.extend([pid, eid])
        with self.conn(immediate=True) as c:
            cur = c.execute(f"UPDATE participants SET {', '.join(parts)} WHERE id=? AND event_id=?", vals)
            if not cur.rowcount:
                raise NotFoundError("Participant not found.")
        return self.get_participant(eid, pid, active_only=False)  # type: ignore[return-value]

    def list_exclusions(self, eid: str) -> List[Dict[str, object]]:
        with self.conn() as c:
            rows = c.execute(
                "SELECT * FROM exclusions WHERE event_id=? ORDER BY created ASC",
                (eid,),
            ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d["bidirectional"] = bool(d["bidirectional"])
            result.append(d)
        return result

    def add_exclusion(self, rule: Dict[str, object]) -> Dict[str, object]:
        eid = str(rule["event_id"])
        rid = str(rule["id"])
        created = str(rule.get("created") or _now_iso())
        with self.conn(immediate=True) as c:
            c.execute(
                """
                INSERT INTO exclusions(id, event_id, giver_id, receiver_id, bidirectional, reason, created)
                VALUES(?,?,?,?,?,?,?)
                """,
                (
                    rid,
                    eid,
                    rule["giver_id"],
                    rule["receiver_id"],
                    1 if rule.get("bidirectional", True) else 0,
                    str(rule.get("reason", "")).strip(),
                    created,
                ),
            )
        return {
            "id": rid,
            "event_id": eid,
            "giver_id": rule["giver_id"],
            "receiver_id": rule["receiver_id"],
            "bidirectional": bool(rule.get("bidirectional", True)),
            "reason": str(rule.get("reason", "")).strip(),
            "created": created,
        }

    def delete_exclusion(self, eid: str, rule_id: str) -> bool:
        with self.conn(immediate=True) as c:
            cur = c.execute("DELETE FROM exclusions WHERE id=? AND event_id=?", (rule_id, eid))
            return cur.rowcount > 0

    def get_assignments(self, eid: str) -> List[Dict[str, object]]:
        with self.conn() as c:
            rows = c.execute("SELECT * FROM assignments WHERE event_id=?", (eid,)).fetchall()
        return [dict(r) for r in rows]

    def get_assignment_for_giver(self, eid: str, giver_id: str) -> Optional[Dict[str, object]]:
        with self.conn() as c:
            row = c.execute(
                "SELECT * FROM assignments WHERE event_id=? AND giver_id=?",
                (eid, giver_id),
            ).fetchone()
        return dict(row) if row else None

    def get_assignment_for_receiver(self, eid: str, receiver_id: str) -> Optional[Dict[str, object]]:
        with self.conn() as c:
            row = c.execute(
                "SELECT * FROM assignments WHERE event_id=? AND receiver_id=?",
                (eid, receiver_id),
            ).fetchone()
        return dict(row) if row else None

    def commit_draw(
        self,
        eid: str,
        assignment_rows: List[Dict[str, str]],
        commitment_root: str,
        expected_version: int = 0,
        deactivate_pid: Optional[str] = None,
        add_participant: Optional[Dict[str, object]] = None,
        notify_changed_givers: Optional[List[str]] = None,
        set_drawn: bool = True,
    ) -> int:
        """Atomically persist initial draw OR zero-leak dropout/late-join repair."""
        now = _now_iso()
        with self.conn(immediate=True) as c:
            ev = c.execute("SELECT drawn, draw_version FROM events WHERE id=?", (eid,)).fetchone()
            if not ev:
                raise NotFoundError("Event not found.")
            if int(ev["draw_version"]) != expected_version:
                raise ConflictError("Draw state changed concurrently. Please refresh and try again.")
            if expected_version == 0 and ev["drawn"]:
                raise ConflictError("The draw has already happened.")

            if add_participant:
                try:
                    c.execute(
                        """
                        INSERT INTO participants(
                            id, event_id, name, email, city, shipping_note, pin_hash,
                            wishlist, wishlist_tags, avoid, wishlist_link, gift_status,
                            reassigned_notice, reassigned_at, unwrap_seen, santa_guess_id, active, created
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            str(add_participant["id"]),
                            eid,
                            str(add_participant["name"]).strip(),
                            str(add_participant.get("email", "")).strip(),
                            str(add_participant.get("city", "")).strip(),
                            str(add_participant.get("shipping_note", "")).strip(),
                            add_participant["pin_hash"],
                            str(add_participant.get("wishlist", "")).strip(),
                            json.dumps(add_participant.get("wishlist_tags") or []),
                            str(add_participant.get("avoid", "")).strip(),
                            str(add_participant.get("wishlist_link", "")).strip(),
                            "not_started",
                            0,
                            "",
                            0,
                            "",
                            1,
                            now,
                        ),
                    )
                except sqlite3.IntegrityError:
                    raise ConflictError("That participant name is already taken in this event.")

            if deactivate_pid:
                cur = c.execute(
                    "UPDATE participants SET active=0, gift_status='dropped' WHERE id=? AND event_id=? AND active=1",
                    (deactivate_pid, eid),
                )
                if not cur.rowcount:
                    raise NotFoundError("Active participant not found.")

            # Replace assignments inside the same atomic transaction.
            c.execute("DELETE FROM assignments WHERE event_id=?", (eid,))
            c.executemany(
                """
                INSERT INTO assignments(event_id, giver_id, receiver_id, salt, commitment, updated_at)
                VALUES(?,?,?,?,?,?)
                """,
                [
                    (eid, r["giver_id"], r["receiver_id"], r["salt"], r["commitment"], now)
                    for r in assignment_rows
                ],
            )

            # Notify only givers whose receiver actually changed.
            if notify_changed_givers:
                c.executemany(
                    """
                    UPDATE participants
                    SET reassigned_notice=1, reassigned_at=?, unwrap_seen=0, gift_status='not_started'
                    WHERE id=? AND event_id=? AND active=1
                    """,
                    [(now, gid, eid) for gid in notify_changed_givers],
                )

            new_version = expected_version + 1
            c.execute(
                "UPDATE events SET drawn=?, draw_commitment=?, draw_version=? WHERE id=?",
                (1 if set_drawn else 0, commitment_root, new_version, eid),
            )
            return new_version

    def add_message(self, msg: Dict[str, str]) -> Dict[str, str]:
        created = msg.get("created") or _now_iso()
        with self.conn(immediate=True) as c:
            c.execute(
                """
                INSERT INTO messages(id, event_id, giver_id, receiver_id, sender_role, body, created)
                VALUES(?,?,?,?,?,?,?)
                """,
                (msg["id"], msg["event_id"], msg["giver_id"], msg["receiver_id"], msg["sender_role"], msg["body"], created),
            )
        return {**msg, "created": created}

    def list_messages_for_pair(self, eid: str, giver_id: str, receiver_id: str) -> List[Dict[str, str]]:
        with self.conn() as c:
            rows = c.execute(
                """
                SELECT id, sender_role, body, created
                FROM messages
                WHERE event_id=? AND giver_id=? AND receiver_id=?
                ORDER BY created ASC
                """,
                (eid, giver_id, receiver_id),
            ).fetchall()
        return [dict(r) for r in rows]

    def add_audit(self, eid: str, action: str, summary: str, meta: Optional[Dict[str, object]] = None) -> Dict[str, object]:
        aid = secrets.token_urlsafe(8)
        created = _now_iso()
        meta_obj = meta or {}
        with self.conn(immediate=True) as c:
            c.execute(
                "INSERT INTO audit_logs(id, event_id, action, summary, meta, created) VALUES(?,?,?,?,?,?)",
                (aid, eid, action, summary, json.dumps(meta_obj), created),
            )
        return {"id": aid, "event_id": eid, "action": action, "summary": summary, "meta": meta_obj, "created": created}

    def list_audits(self, eid: str, limit: int = 30) -> List[Dict[str, object]]:
        with self.conn() as c:
            rows = c.execute(
                "SELECT id, action, summary, meta, created FROM audit_logs WHERE event_id=? ORDER BY created DESC LIMIT ?",
                (eid, limit),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["meta"] = json.loads(d["meta"]) if d["meta"] else {}
            except json.JSONDecodeError:
                d["meta"] = {}
            out.append(d)
        return out

    def add_notification(
        self,
        eid: str,
        recipient_email: str,
        subject: str,
        body_preview: str,
        channel: str = "local_preview",
    ) -> Dict[str, str]:
        nid = secrets.token_urlsafe(8)
        created = _now_iso()
        with self.conn(immediate=True) as c:
            c.execute(
                """
                INSERT INTO notifications(id, event_id, recipient_email, subject, body_preview, channel, created)
                VALUES(?,?,?,?,?,?,?)
                """,
                (nid, eid, recipient_email, subject, body_preview, channel, created),
            )
        return {
            "id": nid,
            "recipient_email": recipient_email,
            "subject": subject,
            "body_preview": body_preview,
            "channel": channel,
            "created": created,
        }

    def list_notifications(self, eid: str, limit: int = 20) -> List[Dict[str, str]]:
        with self.conn() as c:
            rows = c.execute(
                """
                SELECT id, recipient_email, subject, body_preview, channel, created
                FROM notifications WHERE event_id=? ORDER BY created DESC LIMIT ?
                """,
                (eid, limit),
            ).fetchall()
        return [dict(r) for r in rows]


class DynamoDBStore:
    """Single-table Amazon DynamoDB repository with conditional & transactional writes.

    Table schema:
      Partition key: PK (String)
      Sort key:      SK (String)

    Key layout:
      EVENT#<eid> | META
      EVENT#<eid> | PART#<pid>
      EVENT#<eid> | NAME#<lower_name>     (active-name uniqueness lock)
      EVENT#<eid> | EXCL#<rule_id>
      EVENT#<eid> | ASSIGN#<giver_id>
      EVENT#<eid> | MSG#<giver_id>#<receiver_id>#<iso>#<id>
      EVENT#<eid> | AUDIT#<iso>#<id>
      EVENT#<eid> | NOTIF#<iso>#<id>
    """

    backend = "dynamodb"

    def __init__(self, table_name: str, region: Optional[str] = None, endpoint_url: Optional[str] = None):
        import boto3
        from boto3.dynamodb.conditions import Key

        self._Key = Key
        self.table_name = table_name
        kwargs: Dict[str, object] = {
            "region_name": region or os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "ap-south-1"
        }
        ep = endpoint_url or os.getenv("AWS_ENDPOINT_URL", "").strip()
        if ep:
            kwargs["endpoint_url"] = ep
        self.dynamodb = boto3.resource("dynamodb", **kwargs)
        self.client = self.dynamodb.meta.client
        self.table = self.dynamodb.Table(table_name)

    def _pk(self, eid: str) -> str:
        return f"EVENT#{eid}"

    def _to_ddb(self, obj: Dict[str, object]) -> Dict[str, object]:
        out: Dict[str, object] = {}
        for k, v in obj.items():
            if isinstance(v, float):
                out[k] = Decimal(str(v))
            else:
                out[k] = v
        return out

    def _query_prefix(self, eid: str, prefix: str) -> List[Dict[str, object]]:
        items: List[Dict[str, object]] = []
        kwargs = {
            "KeyConditionExpression": self._Key("PK").eq(self._pk(eid)) & self._Key("SK").begins_with(prefix),
        }
        while True:
            resp = self.table.query(**kwargs)
            items.extend(_clean_item(resp.get("Items", [])))  # type: ignore[arg-type]
            lek = resp.get("LastEvaluatedKey")
            if not lek:
                break
            kwargs["ExclusiveStartKey"] = lek
        return items

    def _serialize_item(self, d: Dict[str, object]) -> Dict[str, object]:
        from boto3.dynamodb.types import TypeSerializer

        ser = TypeSerializer()
        return {k: ser.serialize(v) for k, v in self._to_ddb(d).items()}

    def _event_from_item(self, item: Optional[Dict[str, object]]) -> Optional[Dict[str, object]]:
        if not item:
            return None
        d = _clean_item(item)
        assert isinstance(d, dict)
        d.pop("PK", None)
        d.pop("SK", None)
        d["budget"] = _normalize_float(d["budget"])
        d["drawn"] = bool(d.get("drawn", False))
        d["reveal_party"] = bool(d.get("reveal_party", False))
        d["no_mutual_swaps"] = bool(d.get("no_mutual_swaps", True))
        d["draw_version"] = int(d.get("draw_version", 0))
        return d

    def _part_from_item(self, item: Optional[Dict[str, object]]) -> Optional[Dict[str, object]]:
        if not item:
            return None
        d = _clean_item(item)
        assert isinstance(d, dict)
        d.pop("PK", None)
        d.pop("SK", None)
        d["active"] = bool(d.get("active", True))
        d["reassigned_notice"] = bool(d.get("reassigned_notice", False))
        d["unwrap_seen"] = bool(d.get("unwrap_seen", False))
        d["wishlist_tags"] = _parse_tags(d.get("wishlist_tags"))
        return d

    def create_event(self, event: Dict[str, object]) -> Dict[str, object]:
        eid = str(event["id"])
        item = {
            "PK": self._pk(eid),
            "SK": "META",
            "id": eid,
            "name": event["name"],
            "host_name": event.get("host_name", "Organiser"),
            "host_email": event.get("host_email", ""),
            "budget": Decimal(str(float(event["budget"]))),
            "currency": event.get("currency", "₹"),
            "city": event.get("city", ""),
            "shipping_deadline": event.get("shipping_deadline", ""),
            "exchange_date": event.get("exchange_date", ""),
            "no_mutual_swaps": bool(event.get("no_mutual_swaps", True)),
            "drawn": False,
            "reveal_party": False,
            "draw_commitment": "",
            "draw_version": 0,
            "created": str(event.get("created") or _now_iso()),
            "host_hash": event["host_hash"],
        }
        try:
            self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(PK)")
        except Exception as exc:
            if "ConditionalCheckFailed" in str(exc):
                raise ConflictError("Event code already exists.") from exc
            raise
        return self._event_from_item(item)  # type: ignore[return-value]

    def get_event(self, eid: str) -> Optional[Dict[str, object]]:
        resp = self.table.get_item(Key={"PK": self._pk(eid), "SK": "META"})
        return self._event_from_item(resp.get("Item"))

    def update_event(self, eid: str, fields: Dict[str, object]) -> Dict[str, object]:
        allowed = {
            "name", "budget", "currency", "city", "shipping_deadline",
            "exchange_date", "no_mutual_swaps", "reveal_party",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            ev = self.get_event(eid)
            if not ev:
                raise NotFoundError("Event not found.")
            return ev
        expr_parts = []
        names = {}
        vals = {}
        for i, (k, v) in enumerate(updates.items()):
            nk = f"#f{i}"
            vk = f":v{i}"
            names[nk] = k
            vals[vk] = Decimal(str(v)) if isinstance(v, float) else v
            expr_parts.append(f"{nk} = {vk}")
        try:
            resp = self.table.update_item(
                Key={"PK": self._pk(eid), "SK": "META"},
                UpdateExpression="SET " + ", ".join(expr_parts),
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=vals,
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="ALL_NEW",
            )
            return self._event_from_item(resp.get("Attributes"))  # type: ignore[return-value]
        except Exception as exc:
            if "ConditionalCheckFailed" in str(exc):
                raise NotFoundError("Event not found.") from exc
            raise

    def list_participants(self, eid: str, include_inactive: bool = True) -> List[Dict[str, object]]:
        items = [self._part_from_item(x) for x in self._query_prefix(eid, "PART#")]
        parts = [p for p in items if p and (include_inactive or p["active"])]
        parts.sort(key=lambda p: (not p["active"], str(p["name"]).lower()))
        return parts

    def get_participant(self, eid: str, pid: str, active_only: bool = True) -> Optional[Dict[str, object]]:
        resp = self.table.get_item(Key={"PK": self._pk(eid), "SK": f"PART#{pid}"})
        p = self._part_from_item(resp.get("Item"))
        if not p or (active_only and not p["active"]):
            return None
        return p

    def get_participant_by_name(self, eid: str, name: str) -> Optional[Dict[str, object]]:
        target = name.strip().lower()
        for p in self.list_participants(eid, include_inactive=False):
            if str(p["name"]).lower() == target:
                return p
        return None

    def create_participant(self, participant: Dict[str, object]) -> Dict[str, object]:
        eid = str(participant["event_id"])
        pid = str(participant["id"])
        name = str(participant["name"]).strip()
        item = {
            "PK": self._pk(eid),
            "SK": f"PART#{pid}",
            "id": pid,
            "event_id": eid,
            "name": name,
            "email": str(participant.get("email", "")).strip(),
            "city": str(participant.get("city", "")).strip(),
            "shipping_note": str(participant.get("shipping_note", "")).strip(),
            "pin_hash": participant["pin_hash"],
            "wishlist": str(participant.get("wishlist", "")).strip(),
            "wishlist_tags": list(participant.get("wishlist_tags") or []),
            "avoid": str(participant.get("avoid", "")).strip(),
            "wishlist_link": str(participant.get("wishlist_link", "")).strip(),
            "gift_status": "not_started",
            "reassigned_notice": False,
            "reassigned_at": "",
            "unwrap_seen": False,
            "santa_guess_id": "",
            "active": True,
            "created": str(participant.get("created") or _now_iso()),
        }
        name_lock = {
            "PK": self._pk(eid),
            "SK": f"NAME#{name.lower()}",
            "participant_id": pid,
        }
        try:
            self.client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self.table_name,
                            "Item": self._serialize_item(name_lock),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {
                        "Put": {
                            "TableName": self.table_name,
                            "Item": self._serialize_item(item),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                ]
            )
        except Exception as exc:
            if "TransactionCanceled" in str(exc) or "ConditionalCheckFailed" in str(exc):
                raise ConflictError("That participant name is already taken in this event.") from exc
            raise
        return self._part_from_item(item)  # type: ignore[return-value]

    def update_participant(self, eid: str, pid: str, fields: Dict[str, object]) -> Dict[str, object]:
        allowed = {
            "email", "city", "shipping_note", "wishlist", "wishlist_tags",
            "avoid", "wishlist_link", "gift_status", "reassigned_notice",
            "reassigned_at", "unwrap_seen", "santa_guess_id", "active",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            p = self.get_participant(eid, pid, active_only=False)
            if not p:
                raise NotFoundError("Participant not found.")
            return p
        expr_parts, names, vals = [], {}, {}
        for i, (k, v) in enumerate(updates.items()):
            nk, vk = f"#f{i}", f":v{i}"
            names[nk] = k
            vals[vk] = v
            expr_parts.append(f"{nk} = {vk}")
        try:
            resp = self.table.update_item(
                Key={"PK": self._pk(eid), "SK": f"PART#{pid}"},
                UpdateExpression="SET " + ", ".join(expr_parts),
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=vals,
                ConditionExpression="attribute_exists(PK)",
                ReturnValues="ALL_NEW",
            )
            updated = self._part_from_item(resp.get("Attributes"))
            assert updated is not None
            if fields.get("active") is False:
                self.table.delete_item(Key={"PK": self._pk(eid), "SK": f"NAME#{str(updated['name']).lower()}"})
            return updated
        except Exception as exc:
            if "ConditionalCheckFailed" in str(exc):
                raise NotFoundError("Participant not found.") from exc
            raise

    def list_exclusions(self, eid: str) -> List[Dict[str, object]]:
        items = self._query_prefix(eid, "EXCL#")
        for it in items:
            it.pop("PK", None)
            it.pop("SK", None)
            it["bidirectional"] = bool(it.get("bidirectional", True))
        return items

    def add_exclusion(self, rule: Dict[str, object]) -> Dict[str, object]:
        eid = str(rule["event_id"])
        rid = str(rule["id"])
        item = {
            "PK": self._pk(eid),
            "SK": f"EXCL#{rid}",
            "id": rid,
            "event_id": eid,
            "giver_id": rule["giver_id"],
            "receiver_id": rule["receiver_id"],
            "bidirectional": bool(rule.get("bidirectional", True)),
            "reason": str(rule.get("reason", "")).strip(),
            "created": str(rule.get("created") or _now_iso()),
        }
        self.table.put_item(Item=item)
        item.pop("PK")
        item.pop("SK")
        return item

    def delete_exclusion(self, eid: str, rule_id: str) -> bool:
        try:
            self.table.delete_item(
                Key={"PK": self._pk(eid), "SK": f"EXCL#{rule_id}"},
                ConditionExpression="attribute_exists(PK)",
            )
            return True
        except Exception:
            return False

    def get_assignments(self, eid: str) -> List[Dict[str, object]]:
        items = self._query_prefix(eid, "ASSIGN#")
        for it in items:
            it.pop("PK", None)
            it.pop("SK", None)
        return items

    def get_assignment_for_giver(self, eid: str, giver_id: str) -> Optional[Dict[str, object]]:
        resp = self.table.get_item(Key={"PK": self._pk(eid), "SK": f"ASSIGN#{giver_id}"})
        item = resp.get("Item")
        if not item:
            return None
        d = _clean_item(item)
        assert isinstance(d, dict)
        d.pop("PK", None)
        d.pop("SK", None)
        return d

    def get_assignment_for_receiver(self, eid: str, receiver_id: str) -> Optional[Dict[str, object]]:
        for a in self.get_assignments(eid):
            if a.get("receiver_id") == receiver_id:
                return a
        return None

    def commit_draw(
        self,
        eid: str,
        assignment_rows: List[Dict[str, str]],
        commitment_root: str,
        expected_version: int = 0,
        deactivate_pid: Optional[str] = None,
        add_participant: Optional[Dict[str, object]] = None,
        notify_changed_givers: Optional[List[str]] = None,
        set_drawn: bool = True,
    ) -> int:
        now = _now_iso()
        new_version = expected_version + 1
        old_assignments = self.get_assignments(eid)
        tx: List[Dict[str, object]] = [
            {
                "Update": {
                    "TableName": self.table_name,
                    "Key": self._serialize_item({"PK": self._pk(eid), "SK": "META"}),
                    "UpdateExpression": "SET drawn = :d, draw_commitment = :c, draw_version = :nv",
                    "ConditionExpression": "draw_version = :ev",
                    "ExpressionAttributeValues": self._serialize_item({
                        ":d": set_drawn,
                        ":c": commitment_root,
                        ":nv": new_version,
                        ":ev": expected_version,
                    }),
                }
            }
        ]
        if add_participant:
            name = str(add_participant["name"]).strip()
            pid = str(add_participant["id"])
            tx.append({
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._serialize_item({"PK": self._pk(eid), "SK": f"NAME#{name.lower()}", "participant_id": pid}),
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            })
            tx.append({
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._serialize_item({
                        "PK": self._pk(eid),
                        "SK": f"PART#{pid}",
                        "id": pid,
                        "event_id": eid,
                        "name": name,
                        "email": str(add_participant.get("email", "")).strip(),
                        "city": str(add_participant.get("city", "")).strip(),
                        "shipping_note": str(add_participant.get("shipping_note", "")).strip(),
                        "pin_hash": add_participant["pin_hash"],
                        "wishlist": str(add_participant.get("wishlist", "")).strip(),
                        "wishlist_tags": list(add_participant.get("wishlist_tags") or []),
                        "avoid": str(add_participant.get("avoid", "")).strip(),
                        "wishlist_link": str(add_participant.get("wishlist_link", "")).strip(),
                        "gift_status": "not_started",
                        "reassigned_notice": False,
                        "reassigned_at": "",
                        "unwrap_seen": False,
                        "santa_guess_id": "",
                        "active": True,
                        "created": now,
                    }),
                }
            })

        deactivated_name = None
        if deactivate_pid:
            dp = self.get_participant(eid, deactivate_pid, active_only=True)
            if not dp:
                raise NotFoundError("Active participant not found.")
            deactivated_name = str(dp["name"]).lower()
            tx.append({
                "Update": {
                    "TableName": self.table_name,
                    "Key": self._serialize_item({"PK": self._pk(eid), "SK": f"PART#{deactivate_pid}"}),
                    "UpdateExpression": "SET active = :f, gift_status = :s",
                    "ExpressionAttributeValues": self._serialize_item({":f": False, ":s": "dropped"}),
                }
            })
            tx.append({
                "Delete": {
                    "TableName": self.table_name,
                    "Key": self._serialize_item({"PK": self._pk(eid), "SK": f"NAME#{deactivated_name}"}),
                }
            })

        new_givers = {r["giver_id"] for r in assignment_rows}
        for old in old_assignments:
            if old["giver_id"] not in new_givers:
                tx.append({
                    "Delete": {
                        "TableName": self.table_name,
                        "Key": self._serialize_item({"PK": self._pk(eid), "SK": f"ASSIGN#{old['giver_id']}"}),
                    }
                })
        for r in assignment_rows:
            tx.append({
                "Put": {
                    "TableName": self.table_name,
                    "Item": self._serialize_item({
                        "PK": self._pk(eid),
                        "SK": f"ASSIGN#{r['giver_id']}",
                        "event_id": eid,
                        "giver_id": r["giver_id"],
                        "receiver_id": r["receiver_id"],
                        "salt": r["salt"],
                        "commitment": r["commitment"],
                        "updated_at": now,
                    }),
                }
            })

        if notify_changed_givers:
            for gid in notify_changed_givers:
                if add_participant and gid == add_participant["id"]:
                    continue
                tx.append({
                    "Update": {
                        "TableName": self.table_name,
                        "Key": self._serialize_item({"PK": self._pk(eid), "SK": f"PART#{gid}"}),
                        "UpdateExpression": "SET reassigned_notice = :t, reassigned_at = :at, unwrap_seen = :f, gift_status = :s",
                        "ExpressionAttributeValues": self._serialize_item({
                            ":t": True, ":at": now, ":f": False, ":s": "not_started"
                        }),
                    }
                })

        # DynamoDB TransactWriteItems supports up to 100 actions per transaction.
        if len(tx) <= 100:
            try:
                self.client.transact_write_items(TransactItems=tx)
            except Exception as exc:
                if "TransactionCanceled" in str(exc) or "ConditionalCheckFailed" in str(exc):
                    raise ConflictError("Draw state or participant name changed concurrently.") from exc
                raise
        else:
            # Guard version first, then batch writes for >90-person exchanges.
            try:
                self.table.update_item(
                    Key={"PK": self._pk(eid), "SK": "META"},
                    UpdateExpression="SET drawn = :d, draw_commitment = :c, draw_version = :nv",
                    ConditionExpression="draw_version = :ev",
                    ExpressionAttributeValues={
                        ":d": set_drawn,
                        ":c": commitment_root,
                        ":nv": new_version,
                        ":ev": expected_version,
                    },
                )
            except Exception as exc:
                if "ConditionalCheckFailed" in str(exc):
                    raise ConflictError("Draw state changed concurrently.") from exc
                raise
            with self.table.batch_writer() as batch:
                for old in old_assignments:
                    if old["giver_id"] not in new_givers:
                        batch.delete_item(Key={"PK": self._pk(eid), "SK": f"ASSIGN#{old['giver_id']}"})
                for r in assignment_rows:
                    batch.put_item(Item={
                        "PK": self._pk(eid),
                        "SK": f"ASSIGN#{r['giver_id']}",
                        "event_id": eid,
                        "giver_id": r["giver_id"],
                        "receiver_id": r["receiver_id"],
                        "salt": r["salt"],
                        "commitment": r["commitment"],
                        "updated_at": now,
                    })
        return new_version

    def add_message(self, msg: Dict[str, str]) -> Dict[str, str]:
        created = msg.get("created") or _now_iso()
        item = {
            "PK": self._pk(msg["event_id"]),
            "SK": f"MSG#{msg['giver_id']}#{msg['receiver_id']}#{created}#{msg['id']}",
            "id": msg["id"],
            "event_id": msg["event_id"],
            "giver_id": msg["giver_id"],
            "receiver_id": msg["receiver_id"],
            "sender_role": msg["sender_role"],
            "body": msg["body"],
            "created": created,
        }
        self.table.put_item(Item=item)
        return {**msg, "created": created}

    def list_messages_for_pair(self, eid: str, giver_id: str, receiver_id: str) -> List[Dict[str, str]]:
        prefix = f"MSG#{giver_id}#{receiver_id}#"
        items = self._query_prefix(eid, prefix)
        return [
            {
                "id": str(it["id"]),
                "sender_role": str(it["sender_role"]),
                "body": str(it["body"]),
                "created": str(it["created"]),
            }
            for it in items
        ]

    def add_audit(self, eid: str, action: str, summary: str, meta: Optional[Dict[str, object]] = None) -> Dict[str, object]:
        aid = secrets.token_urlsafe(8)
        created = _now_iso()
        item = {
            "PK": self._pk(eid),
            "SK": f"AUDIT#{created}#{aid}",
            "id": aid,
            "event_id": eid,
            "action": action,
            "summary": summary,
            "meta": self._to_ddb(meta or {}),
            "created": created,
        }
        self.table.put_item(Item=item)
        return {"id": aid, "event_id": eid, "action": action, "summary": summary, "meta": meta or {}, "created": created}

    def list_audits(self, eid: str, limit: int = 30) -> List[Dict[str, object]]:
        items = self._query_prefix(eid, "AUDIT#")
        items.sort(key=lambda x: str(x.get("created", "")), reverse=True)
        out = []
        for it in items[:limit]:
            out.append({
                "id": it["id"],
                "action": it["action"],
                "summary": it["summary"],
                "meta": it.get("meta", {}),
                "created": it["created"],
            })
        return out

    def add_notification(
        self,
        eid: str,
        recipient_email: str,
        subject: str,
        body_preview: str,
        channel: str = "local_preview",
    ) -> Dict[str, str]:
        nid = secrets.token_urlsafe(8)
        created = _now_iso()
        item = {
            "PK": self._pk(eid),
            "SK": f"NOTIF#{created}#{nid}",
            "id": nid,
            "recipient_email": recipient_email,
            "subject": subject,
            "body_preview": body_preview,
            "channel": channel,
            "created": created,
        }
        self.table.put_item(Item=item)
        item.pop("PK")
        item.pop("SK")
        return item

    def list_notifications(self, eid: str, limit: int = 20) -> List[Dict[str, str]]:
        items = self._query_prefix(eid, "NOTIF#")
        items.sort(key=lambda x: str(x.get("created", "")), reverse=True)
        return [
            {
                "id": str(it["id"]),
                "recipient_email": str(it.get("recipient_email", "")),
                "subject": str(it["subject"]),
                "body_preview": str(it["body_preview"]),
                "channel": str(it.get("channel", "local_preview")),
                "created": str(it["created"]),
            }
            for it in items[:limit]
        ]


def build_store(db_path: Path) -> object:
    backend = os.getenv("STORAGE_BACKEND", "sqlite").strip().lower()
    table = os.getenv("AWS_DDB_TABLE", "").strip()
    if backend in ("dynamodb", "ddb") and table:
        return DynamoDBStore(table_name=table)
    return SQLiteStore(db_path)
