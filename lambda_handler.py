"""Lightweight, zero-dependency AWS Lambda handler adapting API Gateway HTTP API v2
events directly to the Flask WSGI app (used by infra/template.yaml).
"""
from __future__ import annotations

import base64
import io
from typing import Any, Dict, List, Tuple
from urllib.parse import urlencode

from app import app


def _build_environ(event: Dict[str, Any]) -> Dict[str, Any]:
    http = event.get("requestContext", {}).get("http", {})
    method = http.get("method", event.get("httpMethod", "GET")).upper()
    path = event.get("rawPath") or event.get("path") or "/"
    query = event.get("rawQueryString")
    if query is None:
        qs_params = event.get("queryStringParameters") or {}
        query = urlencode(qs_params)

    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    cookies = event.get("cookies")
    if cookies:
        headers["cookie"] = "; ".join(cookies)

    raw_body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body_bytes = base64.b64decode(raw_body)
    else:
        body_bytes = raw_body.encode("utf-8") if isinstance(raw_body, str) else raw_body

    host_header = headers.get("host", "localhost")
    if ":" in host_header:
        server_name, server_port = host_header.rsplit(":", 1)
    else:
        server_name, server_port = host_header, headers.get("x-forwarded-port", "443")

    environ: Dict[str, Any] = {
        "REQUEST_METHOD": method,
        "SCRIPT_NAME": "",
        "PATH_INFO": path,
        "QUERY_STRING": query,
        "SERVER_NAME": server_name,
        "SERVER_PORT": str(server_port),
        "SERVER_PROTOCOL": http.get("protocol", "HTTP/1.1"),
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": headers.get("x-forwarded-proto", "https"),
        "wsgi.input": io.BytesIO(body_bytes),
        "wsgi.errors": io.StringIO(),
        "wsgi.multithread": False,
        "wsgi.multiprocess": False,
        "wsgi.run_once": False,
        "CONTENT_LENGTH": str(len(body_bytes)),
    }
    if "content-type" in headers:
        environ["CONTENT_TYPE"] = headers["content-type"]
    for key, value in headers.items():
        if key in ("content-type", "content-length"):
            continue
        wsgi_key = "HTTP_" + key.upper().replace("-", "_")
        environ[wsgi_key] = value
    return environ


def handler(event: Dict[str, Any], context: Any = None) -> Dict[str, Any]:
    """AWS Lambda entrypoint for API Gateway HTTP API v2 payload format."""
    status_holder: List[str] = ["200 OK"]
    headers_holder: List[Tuple[str, str]] = []

    def start_response(status: str, response_headers: List[Tuple[str, str]], exc_info: Any = None) -> Any:
        status_holder[0] = status
        headers_holder.extend(response_headers)

    environ = _build_environ(event)
    chunks = list(app.wsgi_app(environ, start_response))
    body_bytes = b"".join(chunks)

    status_code = int(status_holder[0].split(" ", 1)[0])
    out_headers: Dict[str, str] = {}
    cookies: List[str] = []
    for k, v in headers_holder:
        if k.lower() == "set-cookie":
            cookies.append(v)
        else:
            out_headers[k] = v

    content_type = out_headers.get("Content-Type", out_headers.get("content-type", ""))
    is_text = any(
        t in content_type.lower()
        for t in ("text/", "application/json", "image/svg+xml", "application/javascript")
    )
    response: Dict[str, Any] = {
        "statusCode": status_code,
        "headers": out_headers,
        "body": body_bytes.decode("utf-8") if is_text else base64.b64encode(body_bytes).decode("ascii"),
        "isBase64Encoded": not is_text,
    }
    if cookies:
        response["cookies"] = cookies
    return response
