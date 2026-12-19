"""AWS integration helpers: status introspection, optional DynamoDB audit logging,
and optional Amazon SES notifications (gracefully degrading to local preview).
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Dict, Optional
from uuid import uuid4

log = logging.getLogger(__name__)


def aws_region() -> str:
    return os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "ap-south-1"


def storage_backend() -> str:
    explicit = os.getenv("STORAGE_BACKEND", "").strip().lower()
    if explicit in ("dynamodb", "ddb"):
        return "dynamodb"
    if explicit == "sqlite":
        return "sqlite"
    return "sqlite"


def aws_status() -> Dict[str, object]:
    backend = storage_backend()
    ddb_table = os.getenv("AWS_DDB_TABLE", "").strip()
    ses_from = os.getenv("SES_FROM_EMAIL", "").strip()
    bedrock_model = os.getenv("AWS_BEDROCK_MODEL_ID", "").strip()
    endpoint = os.getenv("AWS_ENDPOINT_URL", "").strip()
    return {
        "region": aws_region(),
        "storage_backend": backend,
        "dynamodb_configured": bool(ddb_table),
        "dynamodb_primary": backend == "dynamodb" and bool(ddb_table),
        "dynamodb_endpoint": endpoint or None,
        "ses_configured": bool(ses_from),
        "bedrock_configured": bool(bedrock_model),
        "bedrock_model": bedrock_model or None,
    }


def _ddb_client_kwargs() -> Dict[str, object]:
    kwargs: Dict[str, object] = {"region_name": aws_region()}
    endpoint = os.getenv("AWS_ENDPOINT_URL", "").strip()
    if endpoint:
        kwargs["endpoint_url"] = endpoint
    return kwargs


def log_event(event_name: str, details: Dict[str, object]) -> bool:
    """Best-effort audit record write to DynamoDB when AWS_DDB_TABLE is configured
    in SQLite audit-only mode. Never stores passwords, wishlists, or pairings.
    """
    table_name = os.getenv("AWS_DDB_TABLE", "").strip()
    if not table_name or storage_backend() == "dynamodb":
        return False
    try:
        import boto3

        ddb = boto3.resource("dynamodb", **_ddb_client_kwargs())
        table = ddb.Table(table_name)
        table.put_item(
            Item={
                "event_id": str(uuid4()),
                "event_name": event_name,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "details": {k: str(v) for k, v in details.items()},
            }
        )
        return True
    except Exception:
        log.exception("DynamoDB audit write failed")
        return False


def send_notification_email(
    to_email: Optional[str],
    subject: str,
    body_text: str,
) -> Dict[str, str]:
    """Send an email via Amazon SES when configured, else return local_preview channel."""
    recipient = (to_email or "").strip()
    sender = os.getenv("SES_FROM_EMAIL", "").strip()
    if not recipient or not sender:
        return {"channel": "local_preview", "status": "queued_preview"}
    try:
        import boto3

        ses = boto3.client("ses", region_name=aws_region())
        ses.send_email(
            Source=sender,
            Destination={"ToAddresses": [recipient]},
            Message={
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": {"Text": {"Data": body_text, "Charset": "UTF-8"}},
            },
        )
        return {"channel": "ses", "status": "sent"}
    except Exception:
        log.exception("SES email send failed; keeping preview record")
        return {"channel": "local_preview", "status": "ses_fallback"}
