"""Secret Santa, Sorted — constraint-aware, zero-leak gift exchange platform.

Built for WeMakeDevs x AWS WinterHacks:
- Guaranteed MRV backtracking solver with exclusion rules & no-mutual-swaps
- Zero-leak post-draw dropout repair (O(1) cycle splice + minimal-disruption fallback)
- Zero-leak late-joiner insertion
- Tamper-evident SHA-256 edge & draw commitments
- Anonymous two-way Elf Q&A, structured wishlists, multi-city shipping deadlines
- Gift progress tracker, interactive unwrap reveal, and Grand Reveal Party
- Budget-aware Gift Concierge (Amazon Bedrock optional + local engine)
- Dual persistence: SQLite (local/single-node) or DynamoDB single-table (AWS/LocalStack)
"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import os
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from flask import Flask, Response, jsonify, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from aws_services import aws_status, log_event as ddb_audit_log, send_notification_email
from concierge import suggest_gifts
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
from qr_svg import make_qr_svg
from storage import ConflictError, NotFoundError, build_store

BASE = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("SANTASORTED_DB", str(BASE / "secret_santa.db")))

_secret = os.getenv("FLASK_SECRET_KEY")
if not _secret and os.getenv("APP_ENV") == "production":
    raise RuntimeError("Set FLASK_SECRET_KEY in production.")

app = Flask(__name__)
app.secret_key = _secret or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE") == "1",
    MAX_CONTENT_LENGTH=1_000_000,
)

store = build_store(DB_PATH)

ALLOWED_CURRENCIES = {"₹", "$", "€", "£"}
ALLOWED_GIFT_STATUSES = {"not_started", "bought", "shipped", "delivered"}
ALLOWED_TAGS = {
    "books", "tech", "cozy", "snacks", "stationery",
    "wellness", "games", "experiences", "handmade", "music", "fitness",
}
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Simple in-memory sliding-window rate limiter for auth endpoints.
_rate_buckets: Dict[str, Deque[float]] = defaultdict(deque)


def _check_rate_limit(bucket: str, max_hits: int = 30, window_s: int = 60) -> bool:
    if app.config.get("TESTING"):
        return True
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "local").split(",")[0].strip()
    key = f"{bucket}:{ip}"
    now = time.monotonic()
    dq = _rate_buckets[key]
    while dq and now - dq[0] > window_s:
        dq.popleft()
    if len(dq) >= max_hits:
        return False
    dq.append(now)
    return True


def _hash_secret(value: str) -> str:
    method = "scrypt" if hasattr(hashlib, "scrypt") else "pbkdf2:sha256:600000"
    return generate_password_hash(value, method=method)


def _host_session_marker(event: Dict[str, Any]) -> str:
    """Derive a cookie-safe HMAC session marker instead of storing the raw scrypt hash."""
    secret_bytes = str(app.secret_key).encode("utf-8")
    msg = f"host:{event['id']}:{event['host_hash']}".encode("utf-8")
    return hmac.new(secret_bytes, msg, hashlib.sha256).hexdigest()[:32]


def _fail(msg: str, code: int = 400, **extra: Any):
    payload: Dict[str, Any] = {"error": msg}
    payload.update(extra)
    return jsonify(payload), code


def _clean_text(val: Any, max_len: int) -> str:
    return str(val if val is not None else "").strip()[:max_len]


def _clean_url(val: Any) -> str:
    raw = str(val or "").strip()[:300]
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return raw
    return ""


def _clean_email(val: Any) -> str:
    raw = str(val or "").strip().lower()[:120]
    if raw and not _EMAIL_RE.match(raw):
        return ""
    return raw


def _clean_tags(raw: Any) -> List[str]:
    if not isinstance(raw, list):
        return []
    seen = []
    for item in raw:
        tag = str(item or "").strip().lower()
        if tag in ALLOWED_TAGS and tag not in seen:
            seen.append(tag)
    return seen[:6]


def _clean_date(val: Any) -> str:
    raw = str(val or "").strip()[:10]
    if not raw:
        return ""
    if re.match(r"^\d{4}-\d{2}-\d{2}$", raw):
        return raw
    return ""


def _generate_event_code() -> str:
    for _ in range(25):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        if not store.get_event(code):
            return code
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(10))


def _event_or_none(eid: str) -> Optional[Dict[str, Any]]:
    return store.get_event(eid.strip().upper())


def _host_ok(eid: str, event: Optional[Dict[str, Any]] = None) -> bool:
    ev = event or _event_or_none(eid)
    if not ev:
        return False
    marker = session.get(f"host:{ev['id']}")
    if not marker:
        return False
    return hmac.compare_digest(str(marker), _host_session_marker(ev))


def _current_participant(eid: str) -> Optional[Dict[str, Any]]:
    eid = eid.strip().upper()
    pid = session.get(f"participant:{eid}")
    if not pid:
        return None
    return store.get_participant(eid, str(pid), active_only=True)


def _record_audit(eid: str, action: str, summary: str, meta: Optional[Dict[str, Any]] = None) -> None:
    store.add_audit(eid, action, summary, meta or {})
    ddb_audit_log(action, {"event_id": eid, **(meta or {})})


def _notify(eid: str, to_email: str, subject: str, body: str) -> None:
    res = send_notification_email(to_email, subject, body)
    store.add_notification(
        eid=eid,
        recipient_email=to_email or "group",
        subject=subject,
        body_preview=body[:240],
        channel=res["channel"],
    )


def _build_commitment_rows(eid: str, assignments: Dict[str, str], existing_rows: Optional[Dict[str, Dict[str, Any]]] = None) -> Tuple[List[Dict[str, str]], str]:
    """Preserve existing edge salts/commitments for untouched edges so proofs stay stable."""
    existing = existing_rows or {}
    rows: List[Dict[str, str]] = []
    hashes: List[str] = []
    for giver_id, receiver_id in sorted(assignments.items()):
        prev = existing.get(giver_id)
        if prev and prev.get("receiver_id") == receiver_id and prev.get("salt") and prev.get("commitment"):
            salt = str(prev["salt"])
            comm = str(prev["commitment"])
        else:
            salt = secrets.token_hex(16)
            comm = edge_commitment(eid, giver_id, receiver_id, salt)
        rows.append({
            "giver_id": giver_id,
            "receiver_id": receiver_id,
            "salt": salt,
            "commitment": comm,
        })
        hashes.append(comm)
    return rows, draw_commitment(hashes)


def _public_participant(p: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": p["id"],
        "name": p["name"],
        "city": p.get("city", ""),
        "active": bool(p.get("active", True)),
        "wishlist_ready": bool(str(p.get("wishlist", "")).strip() or p.get("wishlist_tags")),
        "unwrap_seen": bool(p.get("unwrap_seen", False)),
    }


def _aggregate_progress(active_participants: List[Dict[str, Any]]) -> Dict[str, int]:
    counts = {k: 0 for k in ("not_started", "bought", "shipped", "delivered")}
    for p in active_participants:
        st = str(p.get("gift_status", "not_started"))
        if st in counts:
            counts[st] += 1
        else:
            counts["not_started"] += 1
    return counts


def _event_diagnosis(event: Dict[str, Any], active_parts: List[Dict[str, Any]], exclusions: List[Dict[str, Any]]) -> Dict[str, Any]:
    ids = [str(p["id"]) for p in active_parts]
    names = {str(p["id"]): str(p["name"]) for p in active_parts}
    return diagnose_feasibility(
        participant_ids=ids,
        exclusions=exclusions,
        names_by_id=names,
        no_mutual_swaps=bool(event.get("no_mutual_swaps", True)),
        min_participants=3,
    )


def _invite_url(eid: str) -> str:
    return f"{request.host_url.rstrip('/')}/join/{eid}"


@app.after_request
def _security_headers(response: Response) -> Response:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=()")
    return response


# ---------------------------------------------------------------------------
# Pages & meta
# ---------------------------------------------------------------------------

@app.get("/")
def home():
    return render_template("index.html", join_event="", missing_event=False)


@app.get("/join/<eid>")
def join_page(eid: str):
    code = eid.strip().upper()
    if not _event_or_none(code):
        return render_template("index.html", join_event=code, missing_event=True), 404
    return render_template("index.html", join_event=code, missing_event=False)


@app.get("/health")
def health():
    return jsonify(status="ok", backend=store.backend)


@app.get("/api/status")
def status():
    info = aws_status()
    info["active_backend"] = store.backend
    if store.backend == "dynamodb":
        mode = "Amazon DynamoDB primary store (stateless, multi-worker safe)"
    elif info["dynamodb_configured"]:
        mode = "SQLite local store + DynamoDB audit logging"
    else:
        mode = "SQLite local store (set STORAGE_BACKEND=dynamodb for AWS DynamoDB)"
    return jsonify(aws=info, mode=mode)


# ---------------------------------------------------------------------------
# Exchange creation & retrieval
# ---------------------------------------------------------------------------

@app.post("/api/events")
def create_event():
    if not _check_rate_limit("create_event", max_hits=20, window_s=60):
        return _fail("Too many requests. Please wait a minute.", 429)

    d = request.get_json(silent=True) or {}
    name = _clean_text(d.get("name"), 70)
    host_name = _clean_text(d.get("host"), 40)
    host_email = _clean_email(d.get("host_email"))
    currency = str(d.get("currency") or "₹").strip()
    if currency not in ALLOWED_CURRENCIES:
        currency = "₹"
    city = _clean_text(d.get("city"), 60)
    shipping_deadline = _clean_date(d.get("shipping_deadline"))
    exchange_date = _clean_date(d.get("exchange_date"))
    no_mutual_swaps = bool(d.get("no_mutual_swaps", True))

    try:
        budget = float(d.get("budget"))
    except (TypeError, ValueError):
        return _fail("Enter a valid spending limit.")

    if not 2 <= len(name) <= 70 or not host_name or not 1 <= budget <= 100000:
        return _fail("Add an event name (2–70 chars), your name, and a valid spending limit.")

    eid = _generate_event_code()
    token = secrets.token_urlsafe(24)
    host_hash = _hash_secret(token)

    event = store.create_event({
        "id": eid,
        "name": name,
        "host_name": host_name,
        "host_email": host_email,
        "budget": budget,
        "currency": currency,
        "city": city,
        "shipping_deadline": shipping_deadline,
        "exchange_date": exchange_date,
        "no_mutual_swaps": no_mutual_swaps,
        "host_hash": host_hash,
    })

    session[f"host:{eid}"] = _host_session_marker(event)
    _record_audit(eid, "event.created", f"Exchange created by {host_name}.", {"budget": budget, "currency": currency})
    if host_email:
        _notify(
            eid,
            host_email,
            f"Your Secret Santa exchange '{name}' is live!",
            f"Share invite link: {_invite_url(eid)} (Code: {eid}). Keep your organiser key private.",
        )

    return jsonify(
        id=eid,
        name=name,
        budget=budget,
        currency=currency,
        city=city,
        shipping_deadline=shipping_deadline,
        exchange_date=exchange_date,
        no_mutual_swaps=no_mutual_swaps,
        host_token=token,
        invite_url=_invite_url(eid),
    ), 201


@app.get("/api/events/<eid>")
def event_info(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    all_parts = store.list_participants(eid, include_inactive=True)
    active_parts = [p for p in all_parts if p["active"]]
    is_host = _host_ok(eid, ev)

    payload: Dict[str, Any] = {
        "id": eid,
        "name": ev["name"],
        "host_name": ev.get("host_name", "Organiser"),
        "budget": ev["budget"],
        "currency": ev.get("currency", "₹"),
        "city": ev.get("city", ""),
        "shipping_deadline": ev.get("shipping_deadline", ""),
        "exchange_date": ev.get("exchange_date", ""),
        "no_mutual_swaps": bool(ev.get("no_mutual_swaps", True)),
        "drawn": bool(ev["drawn"]),
        "reveal_party": bool(ev.get("reveal_party", False)),
        "draw_version": int(ev.get("draw_version", 0)),
        "draw_commitment": ev.get("draw_commitment", ""),
        "host": is_host,
        "invite_url": _invite_url(eid),
        "active_count": len(active_parts),
        "wishlist_ready_count": sum(
            1 for p in active_parts if str(p.get("wishlist", "")).strip() or p.get("wishlist_tags")
        ),
        "participants": [_public_participant(p) for p in all_parts],
    }

    if is_host:
        exclusions = store.list_exclusions(eid)
        names_by_id = {str(p["id"]): str(p["name"]) for p in all_parts}
        formatted_rules = [
            {
                "id": r["id"],
                "giver_id": r["giver_id"],
                "giver_name": names_by_id.get(str(r["giver_id"]), "Unknown"),
                "receiver_id": r["receiver_id"],
                "receiver_name": names_by_id.get(str(r["receiver_id"]), "Unknown"),
                "bidirectional": bool(r.get("bidirectional", True)),
                "reason": r.get("reason", ""),
            }
            for r in exclusions
        ]
        payload["exclusions"] = formatted_rules
        payload["feasibility"] = _event_diagnosis(ev, active_parts, exclusions)
        payload["gift_progress"] = _aggregate_progress(active_parts)
        payload["audit_logs"] = store.list_audits(eid, limit=25)
        payload["notifications"] = store.list_notifications(eid, limit=20)
        payload["cities"] = sorted({str(p.get("city", "")).strip() for p in active_parts if str(p.get("city", "")).strip()})

        # Only after Reveal Party is explicitly opened may anyone see the full chain.
        if ev.get("drawn") and ev.get("reveal_party"):
            assignments = store.get_assignments(eid)
            payload["reveal_chain"] = [
                {
                    "giver_name": names_by_id.get(str(a["giver_id"]), "?"),
                    "receiver_name": names_by_id.get(str(a["receiver_id"]), "?"),
                }
                for a in sorted(assignments, key=lambda x: names_by_id.get(str(x["giver_id"]), ""))
            ]

    return jsonify(payload)


@app.patch("/api/events/<eid>")
def update_event(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    if not _host_ok(eid, ev):
        return _fail("Organiser access required.", 403)
    d = request.get_json(silent=True) or {}
    updates: Dict[str, Any] = {}
    if "no_mutual_swaps" in d:
        if ev["drawn"]:
            return _fail("Mutual-swap policy cannot be changed after the draw.", 409)
        updates["no_mutual_swaps"] = bool(d["no_mutual_swaps"])
    if "city" in d:
        updates["city"] = _clean_text(d["city"], 60)
    if "shipping_deadline" in d:
        updates["shipping_deadline"] = _clean_date(d["shipping_deadline"])
    if "exchange_date" in d:
        updates["exchange_date"] = _clean_date(d["exchange_date"])
    if "budget" in d:
        try:
            b = float(d["budget"])
            if 1 <= b <= 100000:
                updates["budget"] = b
        except (TypeError, ValueError):
            return _fail("Enter a valid spending limit.")
    updated = store.update_event(str(ev["id"]), updates)
    _record_audit(str(ev["id"]), "event.updated", "Exchange settings updated.", {"fields": sorted(updates.keys())})
    return jsonify(ok=True, no_mutual_swaps=updated["no_mutual_swaps"], budget=updated["budget"])


@app.get("/api/events/<eid>/qr")
def event_qr(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    url = _invite_url(str(ev["id"]))
    svg = make_qr_svg(url)
    return Response(svg, mimetype="image/svg+xml", headers={"Cache-Control": "public, max-age=300"})


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

@app.post("/api/events/<eid>/host-login")
def host_login(eid: str):
    if not _check_rate_limit("host_login", max_hits=20, window_s=60):
        return _fail("Too many login attempts. Please wait a minute.", 429)
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    d = request.get_json(silent=True) or {}
    if not check_password_hash(str(ev["host_hash"]), str(d.get("token", ""))):
        return _fail("Invalid organiser access key.", 403)
    session[f"host:{ev['id']}"] = _host_session_marker(ev)
    return jsonify(ok=True)


@app.post("/api/events/<eid>/join")
def join(eid: str):
    if not _check_rate_limit("join", max_hits=30, window_s=60):
        return _fail("Too many join requests. Please wait a minute.", 429)
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    if ev["drawn"]:
        return _fail(
            "Registration is closed because the draw is complete. Ask the organiser to use 'Late Join' to splice you in.",
            409,
        )

    d = request.get_json(silent=True) or {}
    name = _clean_text(d.get("name"), 40)
    pin = str(d.get("pin", ""))
    city = _clean_text(d.get("city"), 60)
    email = _clean_email(d.get("email"))
    if not 2 <= len(name) <= 40 or len(pin) < 6:
        return _fail("Use a name (2–40 characters) and a passphrase of at least 6 characters.")

    pid = secrets.token_urlsafe(12)
    try:
        store.create_participant({
            "id": pid,
            "event_id": eid,
            "name": name,
            "email": email,
            "city": city,
            "pin_hash": _hash_secret(pin),
        })
    except ConflictError as exc:
        return _fail(str(exc), 409)

    session[f"participant:{eid}"] = pid
    _record_audit(eid, "participant.joined", f"{name} joined the exchange.", {"city": city or "unspecified"})
    return jsonify(ok=True, name=name), 201


@app.post("/api/events/<eid>/participant-login")
def participant_login(eid: str):
    if not _check_rate_limit("participant_login", max_hits=25, window_s=60):
        return _fail("Too many login attempts. Please wait a minute.", 429)
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    d = request.get_json(silent=True) or {}
    name = _clean_text(d.get("name"), 40)
    pin = str(d.get("pin", ""))
    p = store.get_participant_by_name(eid, name)
    if not p or not check_password_hash(str(p["pin_hash"]), pin):
        return _fail("Name or passphrase is incorrect.", 403)
    session[f"participant:{eid}"] = p["id"]
    return jsonify(ok=True, name=p["name"])


@app.post("/api/logout/<eid>")
def logout(eid: str):
    code = eid.strip().upper()
    role = (request.get_json(silent=True) or {}).get("role")
    if role == "host":
        session.pop(f"host:{code}", None)
    elif role == "participant":
        session.pop(f"participant:{code}", None)
    else:
        session.pop(f"participant:{code}", None)
        session.pop(f"host:{code}", None)
    return jsonify(ok=True)


# ---------------------------------------------------------------------------
# Participant private space, wishlist, unwrap, gift status & concierge
# ---------------------------------------------------------------------------

@app.get("/api/events/<eid>/me")
def me(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    p = _current_participant(eid)
    if not p:
        return _fail("Sign in as a participant first.", 401)

    active_parts = store.list_participants(eid, include_inactive=False)
    parts_by_id = {str(x["id"]): x for x in active_parts}

    recipient_payload = None
    proof_payload = None
    msg_from_santa_count = 0
    msg_to_recipient_count = 0
    santa_guess_result = None

    if ev["drawn"]:
        my_assign = store.get_assignment_for_giver(eid, str(p["id"]))
        if my_assign:
            rec = parts_by_id.get(str(my_assign["receiver_id"]))
            if rec:
                recipient_payload = {
                    "name": rec["name"],
                    "city": rec.get("city", ""),
                    "shipping_note": rec.get("shipping_note", ""),
                    "wishlist": rec.get("wishlist", ""),
                    "wishlist_tags": rec.get("wishlist_tags", []),
                    "avoid": rec.get("avoid", ""),
                    "wishlist_link": rec.get("wishlist_link", ""),
                }
                msg_to_recipient_count = len(store.list_messages_for_pair(eid, str(p["id"]), str(rec["id"])))
            proof_payload = {
                "event_id": eid,
                "giver_id": p["id"],
                "receiver_id": my_assign["receiver_id"],
                "salt": my_assign.get("salt", ""),
                "edge_commitment": my_assign.get("commitment", ""),
                "draw_commitment": ev.get("draw_commitment", ""),
                "draw_version": int(ev.get("draw_version", 0)),
            }

        incoming_assign = store.get_assignment_for_receiver(eid, str(p["id"]))
        if incoming_assign:
            msg_from_santa_count = len(
                store.list_messages_for_pair(eid, str(incoming_assign["giver_id"]), str(p["id"]))
            )
            if ev.get("reveal_party") and p.get("santa_guess_id"):
                true_santa = parts_by_id.get(str(incoming_assign["giver_id"]))
                guessed = parts_by_id.get(str(p["santa_guess_id"]))
                if true_santa:
                    santa_guess_result = {
                        "guessed_name": guessed["name"] if guessed else "Someone",
                        "actual_santa_name": true_santa["name"],
                        "correct": str(p["santa_guess_id"]) == str(true_santa["id"]),
                    }

    # Reveal party chain (only visible once organiser unlocks Reveal Party).
    reveal_chain = None
    if ev.get("drawn") and ev.get("reveal_party"):
        all_parts = store.list_participants(eid, include_inactive=True)
        names_by_id = {str(x["id"]): str(x["name"]) for x in all_parts}
        reveal_chain = [
            {
                "giver_name": names_by_id.get(str(a["giver_id"]), "?"),
                "receiver_name": names_by_id.get(str(a["receiver_id"]), "?"),
            }
            for a in sorted(store.get_assignments(eid), key=lambda x: names_by_id.get(str(x["giver_id"]), ""))
        ]

    # Incoming gift status (without exposing Santa identity).
    incoming_gift_status = None
    if ev.get("drawn"):
        incoming_a = store.get_assignment_for_receiver(eid, str(p["id"]))
        if incoming_a:
            santa = parts_by_id.get(str(incoming_a["giver_id"]))
            if santa:
                incoming_gift_status = str(santa.get("gift_status", "not_started"))

    cross_city = False
    if recipient_payload and p.get("city") and recipient_payload.get("city"):
        cross_city = str(p["city"]).strip().lower() != str(recipient_payload["city"]).strip().lower()

    return jsonify(
        event_id=eid,
        event_name=ev["name"],
        name=p["name"],
        email=p.get("email", ""),
        city=p.get("city", ""),
        shipping_note=p.get("shipping_note", ""),
        wishlist=p.get("wishlist", ""),
        wishlist_tags=p.get("wishlist_tags", []),
        avoid=p.get("avoid", ""),
        wishlist_link=p.get("wishlist_link", ""),
        gift_status=p.get("gift_status", "not_started"),
        incoming_gift_status=incoming_gift_status,
        reassigned_notice=bool(p.get("reassigned_notice", False)),
        reassigned_at=p.get("reassigned_at", ""),
        unwrap_seen=bool(p.get("unwrap_seen", False)),
        drawn=bool(ev["drawn"]),
        reveal_party=bool(ev.get("reveal_party", False)),
        draw_version=int(ev.get("draw_version", 0)),
        draw_commitment=ev.get("draw_commitment", ""),
        budget=ev["budget"],
        currency=ev.get("currency", "₹"),
        shipping_deadline=ev.get("shipping_deadline", ""),
        exchange_date=ev.get("exchange_date", ""),
        cross_city=cross_city,
        recipient=recipient_payload,
        proof=proof_payload,
        msg_to_recipient_count=msg_to_recipient_count,
        msg_from_santa_count=msg_from_santa_count,
        guess_candidates=[{"id": x["id"], "name": x["name"]} for x in active_parts if x["id"] != p["id"]],
        santa_guess_id=p.get("santa_guess_id", ""),
        santa_guess_result=santa_guess_result,
        reveal_chain=reveal_chain,
        available_tags=sorted(ALLOWED_TAGS),
    )


@app.put("/api/events/<eid>/wishlist")
def wishlist(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    p = _current_participant(eid)
    if not p:
        return _fail("Sign in first.", 401)
    d = request.get_json(silent=True) or {}
    w = _clean_text(d.get("wishlist"), 1500)
    avoid = _clean_text(d.get("avoid"), 300)
    link = _clean_url(d.get("wishlist_link"))
    if d.get("wishlist_link") and not link:
        return _fail("Wishlist link must start with http:// or https://")
    city = _clean_text(d.get("city"), 60)
    shipping_note = _clean_text(d.get("shipping_note"), 220)
    email = _clean_email(d.get("email"))
    tags = _clean_tags(d.get("wishlist_tags"))

    store.update_participant(eid, str(p["id"]), {
        "wishlist": w,
        "wishlist_tags": tags,
        "avoid": avoid,
        "wishlist_link": link,
        "city": city,
        "shipping_note": shipping_note,
        "email": email,
    })
    return jsonify(ok=True)


@app.post("/api/events/<eid>/unwrap")
def mark_unwrap(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    p = _current_participant(eid)
    if not p:
        return _fail("Sign in first.", 401)
    store.update_participant(eid, str(p["id"]), {"unwrap_seen": True, "reassigned_notice": False})
    return jsonify(ok=True)


@app.put("/api/events/<eid>/gift-status")
def update_gift_status(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    p = _current_participant(eid)
    if not p:
        return _fail("Sign in first.", 401)
    if not ev["drawn"]:
        return _fail("Gift tracking unlocks after the draw.", 409)
    d = request.get_json(silent=True) or {}
    status_val = str(d.get("status", "")).strip().lower()
    if status_val not in ALLOWED_GIFT_STATUSES:
        return _fail("Invalid gift status.")

    store.update_participant(eid, str(p["id"]), {"gift_status": status_val})
    if status_val in ("shipped", "delivered"):
        assign = store.get_assignment_for_giver(eid, str(p["id"]))
        if assign:
            rec = store.get_participant(eid, str(assign["receiver_id"]))
            if rec:
                label = "is on the way! 📦" if status_val == "shipped" else "has arrived! 🎁"
                _notify(
                    eid,
                    str(rec.get("email", "")),
                    f"Psst — your Secret Santa gift {label}",
                    f"Your Secret Santa marked your gift for '{ev['name']}' as {status_val}. Identity still secret!",
                )
    return jsonify(ok=True, status=status_val)


@app.get("/api/events/<eid>/concierge")
def gift_concierge(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    p = _current_participant(eid)
    if not p:
        return _fail("Sign in first.", 401)
    if not ev["drawn"]:
        return _fail("Draw must complete before generating gift ideas.", 409)
    assign = store.get_assignment_for_giver(eid, str(p["id"]))
    if not assign:
        return _fail("No recipient assigned yet.", 404)
    rec = store.get_participant(eid, str(assign["receiver_id"]))
    if not rec:
        return _fail("Recipient unavailable.", 404)

    cross_city = False
    if p.get("city") and rec.get("city"):
        cross_city = str(p["city"]).strip().lower() != str(rec["city"]).strip().lower()
    elif ev.get("shipping_deadline"):
        cross_city = True

    result = suggest_gifts(
        wishlist=str(rec.get("wishlist", "")),
        tags=list(rec.get("wishlist_tags", [])),
        avoid=str(rec.get("avoid", "")),
        budget=float(ev["budget"]),
        currency=str(ev.get("currency", "₹")),
        cross_city=cross_city,
    )
    return jsonify(result)


# ---------------------------------------------------------------------------
# Anonymous two-way Elf Q&A
# ---------------------------------------------------------------------------

def _resolve_thread(eid: str, pid: str, channel: str) -> Optional[Tuple[str, str, str]]:
    """Return (giver_id, receiver_id, sender_role) strictly bound to the signed-in participant."""
    if channel == "to_recipient":
        assign = store.get_assignment_for_giver(eid, pid)
        if not assign:
            return None
        return str(assign["giver_id"]), str(assign["receiver_id"]), "santa"
    if channel == "from_santa":
        assign = store.get_assignment_for_receiver(eid, pid)
        if not assign:
            return None
        return str(assign["giver_id"]), str(assign["receiver_id"]), "recipient"
    return None


@app.get("/api/events/<eid>/messages/<channel>")
def get_messages(eid: str, channel: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    p = _current_participant(eid)
    if not p:
        return _fail("Sign in first.", 401)
    if not ev["drawn"]:
        return _fail("Anonymous Elf Q&A opens after the draw.", 409)
    resolved = _resolve_thread(eid, str(p["id"]), channel)
    if not resolved:
        return _fail("Message thread not available.", 404)
    gid, rid, my_role = resolved
    msgs = store.list_messages_for_pair(eid, gid, rid)
    return jsonify(channel=channel, my_role=my_role, messages=msgs)


@app.post("/api/events/<eid>/messages/<channel>")
def post_message(eid: str, channel: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    p = _current_participant(eid)
    if not p:
        return _fail("Sign in first.", 401)
    if not ev["drawn"]:
        return _fail("Anonymous Elf Q&A opens after the draw.", 409)
    resolved = _resolve_thread(eid, str(p["id"]), channel)
    if not resolved:
        return _fail("Message thread not available.", 404)
    gid, rid, my_role = resolved

    d = request.get_json(silent=True) or {}
    body = _clean_text(d.get("body"), 500)
    if not body:
        return _fail("Write a short message first.")

    msg = store.add_message({
        "id": secrets.token_urlsafe(8),
        "event_id": eid,
        "giver_id": gid,
        "receiver_id": rid,
        "sender_role": my_role,
        "body": body,
    })
    return jsonify(ok=True, message=msg), 201


# ---------------------------------------------------------------------------
# Exclusion rules & feasibility diagnostics
# ---------------------------------------------------------------------------

@app.post("/api/events/<eid>/exclusions")
def add_exclusion(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    if not _host_ok(eid, ev):
        return _fail("Organiser access required.", 403)
    if ev["drawn"]:
        return _fail("Exclusion rules are locked after the draw.", 409)

    d = request.get_json(silent=True) or {}
    gid = str(d.get("giver_id", "")).strip()
    rid = str(d.get("receiver_id", "")).strip()
    bidirectional = bool(d.get("bidirectional", True))
    reason = _clean_text(d.get("reason"), 40)

    if not gid or not rid or gid == rid:
        return _fail("Choose two different participants for an off-limits rule.")
    if not store.get_participant(eid, gid) or not store.get_participant(eid, rid):
        return _fail("Both participants must be active in this event.", 404)

    existing = store.list_exclusions(eid)
    for r in existing:
        if r["giver_id"] == gid and r["receiver_id"] == rid and bool(r.get("bidirectional", True)) == bidirectional:
            return _fail("That exclusion rule already exists.", 409)
        if bidirectional and r["giver_id"] == rid and r["receiver_id"] == gid and bool(r.get("bidirectional", True)):
            return _fail("That exclusion rule already exists.", 409)

    rule = store.add_exclusion({
        "id": secrets.token_urlsafe(8),
        "event_id": eid,
        "giver_id": gid,
        "receiver_id": rid,
        "bidirectional": bidirectional,
        "reason": reason,
    })
    _record_audit(eid, "exclusion.added", "Added an off-limits pairing rule.", {"bidirectional": bidirectional})
    active = store.list_participants(eid, include_inactive=False)
    feas = _event_diagnosis(ev, active, store.list_exclusions(eid))
    return jsonify(ok=True, rule=rule, feasibility=feas), 201


@app.delete("/api/events/<eid>/exclusions/<rule_id>")
def delete_exclusion(eid: str, rule_id: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    if not _host_ok(eid, ev):
        return _fail("Organiser access required.", 403)
    if ev["drawn"]:
        return _fail("Exclusion rules are locked after the draw.", 409)
    if not store.delete_exclusion(eid, rule_id):
        return _fail("Rule not found.", 404)
    active = store.list_participants(eid, include_inactive=False)
    feas = _event_diagnosis(ev, active, store.list_exclusions(eid))
    return jsonify(ok=True, feasibility=feas)


@app.get("/api/events/<eid>/feasibility")
def feasibility(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    if not _host_ok(eid, ev):
        return _fail("Organiser access required.", 403)
    active = store.list_participants(eid, include_inactive=False)
    rules = store.list_exclusions(eid)
    return jsonify(_event_diagnosis(ev, active, rules))


# ---------------------------------------------------------------------------
# Draw, Zero-Leak Dropout Repair & Late Joiner Insertion
# ---------------------------------------------------------------------------

@app.post("/api/events/<eid>/draw")
def draw(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    if not _host_ok(eid, ev):
        return _fail("Organiser access required.", 403)
    if ev["drawn"]:
        return _fail("The draw has already happened. Use Dropout Repair or Late Join if the group changes.", 409)

    active = store.list_participants(eid, include_inactive=False)
    ids = [str(p["id"]) for p in active]
    rules = store.list_exclusions(eid)
    names = {str(p["id"]): str(p["name"]) for p in active}

    if len(ids) < 3:
        return _fail("At least 3 active participants are required for a fair Secret Santa draw.")

    forbidden = normalize_exclusions(ids, rules)
    try:
        assignments = solve_matching(
            participant_ids=ids,
            forbidden=forbidden,
            no_mutual_swaps=bool(ev.get("no_mutual_swaps", True)),
        )
    except InfeasibleDrawError as exc:
        diag = diagnose_feasibility(
            ids, rules, names_by_id=names, no_mutual_swaps=bool(ev.get("no_mutual_swaps", True))
        )
        return _fail(str(exc), 409, feasibility=diag)

    rows, root = _build_commitment_rows(eid, assignments)
    try:
        new_ver = store.commit_draw(
            eid=eid,
            assignment_rows=rows,
            commitment_root=root,
            expected_version=int(ev.get("draw_version", 0)),
        )
    except ConflictError as exc:
        return _fail(str(exc), 409)

    _record_audit(
        eid,
        "event.draw_completed",
        f"Valid draw locked for {len(ids)} participants ({len(rules)} exclusion rule(s)).",
        {"participants": len(ids), "rules": len(rules), "draw_version": new_ver, "commitment": root[:16]},
    )
    for p in active:
        _notify(
            eid,
            str(p.get("email", "")),
            f"Secret Santa draw is ready — {ev['name']}!",
            f"Sign in at {_invite_url(eid)} with your name and passphrase to unwrap your secret match.",
        )

    return jsonify(
        ok=True,
        message="Secret Santa assignments are locked with a SHA-256 commitment. Each participant can now privately unwrap their match!",
        draw_version=new_ver,
        draw_commitment=root,
        participants=len(ids),
    )


@app.post("/api/events/<eid>/participants/<pid>/remove")
def remove_participant(eid: str, pid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    if not _host_ok(eid, ev):
        return _fail("Organiser access required.", 403)

    target = store.get_participant(eid, pid, active_only=True)
    if not target:
        return _fail("Participant not found.", 404)

    # Pre-draw: simple removal.
    if not ev["drawn"]:
        store.update_participant(eid, pid, {"active": False})
        _record_audit(eid, "participant.removed", f"{target['name']} removed before the draw.")
        return jsonify(ok=True, mode="pre_draw", message=f"{target['name']} was removed before the draw.")

    # Post-draw: zero-leak cycle splice / minimal-disruption repair!
    active = store.list_participants(eid, include_inactive=False)
    remaining_ids = [str(p["id"]) for p in active if str(p["id"]) != pid]
    if len(remaining_ids) < 2:
        return _fail("At least 2 participants must remain in the exchange.", 409)

    current_rows = store.get_assignments(eid)
    current_map = {str(r["giver_id"]): str(r["receiver_id"]) for r in current_rows}
    existing_by_giver = {str(r["giver_id"]): r for r in current_rows}
    rules = store.list_exclusions(eid)

    try:
        repair = repair_after_dropout(
            remaining_ids=remaining_ids,
            current_assignments=current_map,
            dropped_id=pid,
            exclusions=rules,
            no_mutual_swaps=bool(ev.get("no_mutual_swaps", True)),
        )
    except InfeasibleDrawError as exc:
        return _fail(str(exc), 409)

    before_root = str(ev.get("draw_commitment", ""))
    rows, after_root = _build_commitment_rows(eid, repair["assignments"], existing_rows=existing_by_giver)  # type: ignore[arg-type]
    changed_givers: List[str] = list(repair["changed_givers"])  # type: ignore[arg-type]

    try:
        new_ver = store.commit_draw(
            eid=eid,
            assignment_rows=rows,
            commitment_root=after_root,
            expected_version=int(ev.get("draw_version", 0)),
            deactivate_pid=pid,
            notify_changed_givers=changed_givers,
        )
    except ConflictError as exc:
        return _fail(str(exc), 409)

    if repair.get("relaxed_mutual_swap"):
        store.update_event(eid, {"no_mutual_swaps": False})

    # Notify ONLY the affected giver(s) without telling the organiser who they are!
    parts_by_id = {str(p["id"]): p for p in active}
    for gid in changed_givers:
        gp = parts_by_id.get(gid)
        if gp:
            _notify(
                eid,
                str(gp.get("email", "")),
                f"Quiet update to your Secret Santa match — {ev['name']}",
                f"A participant dropped out, so only your assignment was quietly updated. Sign in at {_invite_url(eid)} to re-unwrap.",
            )

    summary = (
        f"Zero-leak dropout repair after {target['name']} left: "
        f"{len(changed_givers)} giver(s) updated, {repair['unchanged_count']} untouched ({repair['strategy']})."
    )
    _record_audit(
        eid,
        "draw.dropout_repaired",
        summary,
        {
            "strategy": repair["strategy"],
            "changed_count": len(changed_givers),
            "unchanged_count": repair["unchanged_count"],
            "draw_version": new_ver,
            "commitment_before": before_root[:16],
            "commitment_after": after_root[:16],
        },
    )

    return jsonify(
        ok=True,
        mode="post_draw_repair",
        strategy=repair["strategy"],
        changed_givers_count=len(changed_givers),
        unchanged_count=repair["unchanged_count"],
        total_remaining=repair["total_count"],
        relaxed_mutual_swap=bool(repair.get("relaxed_mutual_swap")),
        commitment_before=before_root,
        commitment_after=after_root,
        draw_version=new_ver,
        message=repair["note"],
    )


@app.post("/api/events/<eid>/late-join")
def late_join(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    if not _host_ok(eid, ev):
        return _fail("Organiser access required.", 403)
    if not ev["drawn"]:
        return _fail("The draw hasn't happened yet — they can join normally with the invite code.", 409)

    d = request.get_json(silent=True) or {}
    name = _clean_text(d.get("name"), 40)
    pin = str(d.get("pin", ""))
    city = _clean_text(d.get("city"), 60)
    email = _clean_email(d.get("email"))
    if not 2 <= len(name) <= 40 or len(pin) < 6:
        return _fail("Provide a name (2–40 chars) and temporary passphrase (6+ chars).")

    active = store.list_participants(eid, include_inactive=False)
    existing_ids = [str(p["id"]) for p in active]
    current_rows = store.get_assignments(eid)
    current_map = {str(r["giver_id"]): str(r["receiver_id"]) for r in current_rows}
    existing_by_giver = {str(r["giver_id"]): r for r in current_rows}
    rules = store.list_exclusions(eid)

    new_pid = secrets.token_urlsafe(12)
    try:
        repair = insert_late_joiner(
            existing_ids=existing_ids,
            current_assignments=current_map,
            new_id=new_pid,
            exclusions=rules,
            no_mutual_swaps=bool(ev.get("no_mutual_swaps", True)),
        )
    except InfeasibleDrawError as exc:
        return _fail(str(exc), 409)

    before_root = str(ev.get("draw_commitment", ""))
    rows, after_root = _build_commitment_rows(eid, repair["assignments"], existing_rows=existing_by_giver)  # type: ignore[arg-type]
    changed_existing = [g for g in repair["changed_givers"] if g != new_pid]  # type: ignore[union-attr]

    try:
        new_ver = store.commit_draw(
            eid=eid,
            assignment_rows=rows,
            commitment_root=after_root,
            expected_version=int(ev.get("draw_version", 0)),
            add_participant={
                "id": new_pid,
                "name": name,
                "email": email,
                "city": city,
                "pin_hash": _hash_secret(pin),
            },
            notify_changed_givers=changed_existing,
        )
    except ConflictError as exc:
        return _fail(str(exc), 409)

    parts_by_id = {str(p["id"]): p for p in active}
    for gid in changed_existing:
        gp = parts_by_id.get(gid)
        if gp:
            _notify(
                eid,
                str(gp.get("email", "")),
                f"Quiet update to your Secret Santa match — {ev['name']}",
                f"A late joiner was added, so only your assignment changed. Sign in at {_invite_url(eid)} to unwrap your new match.",
            )
    _notify(
        eid,
        email,
        f"You're spliced into {ev['name']}!",
        f"Sign in at {_invite_url(eid)} with your name ({name}) and temporary passphrase to see your match.",
    )

    _record_audit(
        eid,
        "draw.late_join_spliced",
        f"Late joiner {name} spliced in: {len(changed_existing)} existing giver(s) changed, {repair['unchanged_count']} untouched.",
        {
            "strategy": repair["strategy"],
            "existing_changed": len(changed_existing),
            "unchanged_count": repair["unchanged_count"],
            "draw_version": new_ver,
            "commitment_before": before_root[:16],
            "commitment_after": after_root[:16],
        },
    )

    return jsonify(
        ok=True,
        strategy=repair["strategy"],
        existing_givers_changed=len(changed_existing),
        unchanged_count=repair["unchanged_count"],
        commitment_before=before_root,
        commitment_after=after_root,
        draw_version=new_ver,
        message=repair["note"],
    ), 201


# ---------------------------------------------------------------------------
# Grand Reveal Party & Guess Your Santa
# ---------------------------------------------------------------------------

@app.post("/api/events/<eid>/reveal-party")
def toggle_reveal_party(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    if not _host_ok(eid, ev):
        return _fail("Organiser access required.", 403)
    if not ev["drawn"]:
        return _fail("Run the draw before opening Reveal Party.", 409)
    d = request.get_json(silent=True) or {}
    enabled = bool(d.get("enabled", True))
    store.update_event(eid, {"reveal_party": enabled})
    _record_audit(eid, "event.reveal_party", "Grand Reveal Party opened!" if enabled else "Grand Reveal Party hidden.")
    return jsonify(ok=True, reveal_party=enabled)


@app.post("/api/events/<eid>/guess-santa")
def guess_santa(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    p = _current_participant(eid)
    if not p:
        return _fail("Sign in first.", 401)
    if not ev["drawn"]:
        return _fail("Draw has not happened yet.", 409)
    d = request.get_json(silent=True) or {}
    guess_id = str(d.get("santa_id", "")).strip()
    if not guess_id or guess_id == p["id"]:
        return _fail("Pick another participant as your guess.")
    if not store.get_participant(eid, guess_id, active_only=True):
        return _fail("Selected participant not found.", 404)
    store.update_participant(eid, str(p["id"]), {"santa_guess_id": guess_id})
    return jsonify(ok=True, saved=True)


# ---------------------------------------------------------------------------
# Spoiler-free CSV summary export for organiser
# ---------------------------------------------------------------------------

@app.get("/api/events/<eid>/export-summary")
def export_summary(eid: str):
    ev = _event_or_none(eid)
    if not ev:
        return _fail("Event not found.", 404)
    eid = str(ev["id"])
    if not _host_ok(eid, ev):
        return _fail("Organiser access required.", 403)

    participants = store.list_participants(eid, include_inactive=True)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Name", "City", "Active", "Wishlist Ready", "Gift Status (Anonymous)", "Unwrap Seen"])
    for p in participants:
        writer.writerow([
            p["name"],
            p.get("city", ""),
            "Yes" if p["active"] else "Removed",
            "Yes" if (str(p.get("wishlist", "")).strip() or p.get("wishlist_tags")) else "No",
            p.get("gift_status", "not_started") if ev["drawn"] else "Pending draw",
            "Yes" if p.get("unwrap_seen") else "No",
        ])
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="secretsanta-{eid}-summary.csv"'},
    )


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "5000")),
        debug=os.getenv("FLASK_DEBUG") == "1",
    )
